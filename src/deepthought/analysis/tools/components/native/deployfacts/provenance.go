package main

import (
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"runtime"
	"sort"
	"strconv"
	"strings"
	"sync"

	"gopkg.in/yaml.v3"
	helmchart "helm.sh/helm/v3/pkg/chart"
	"helm.sh/helm/v3/pkg/releaseutil"
)

// Values provenance: which default value of the repository's values.yaml
// files a rendered field holds. Each string value is wrapped in markers that
// no template writes (private-use characters around a number) and the chart
// is rendered again by Helm itself. A rendered document that, with the
// markers taken out, is exactly the document the plain render gives was
// rendered the same way, so each marked span in it is text the value put
// there (through tpl, include or a pipeline). Values that change how a
// document renders (an eq test, b64enc, trunc, a schema pattern) leave it
// different: those documents are rendered again with half the values
// marked, and so on down to single values, which then give no provenance
// for that document. A render budget bounds the search; documents it does
// not settle are listed as unsettled.

const (
	markOpen  = ""
	markMid   = ""
	markClose = ""
	// Renders per chart beyond the plain and the fully marked one.
	renderBudget = 600
)

var markers = regexp.MustCompile("([0-9]+)|")

// leaf is one string default of a values.yaml file of the repository.
type leaf struct {
	chart *helmchart.Chart // the chart whose Values hold it (by path)
	where string           // that chart's ChartFullPath
	path  []interface{}    // map keys (string) and list indices (int)
	file  string           // relative to ROOT
	line  int
	key   string // the dotted key, list indices in brackets
	text  string // the value
}

type valueRef struct {
	File string `json:"file"`
	Line int    `json:"line"`
	Key  string `json:"key"`
}

// fieldOrigin is a rendered scalar (a mapping key when Key is set) and the
// values whose text it holds, outermost first.
type fieldOrigin struct {
	Document int           `json:"document"`
	Path     []interface{} `json:"path"`
	Key      bool          `json:"key,omitempty"`
	Values   []valueRef    `json:"values"`
	// Text the field holds outside every value, else omitted: the field
	// is wholly the values' text.
	Partial bool `json:"partial,omitempty"`
	// Found by siblings (see siblings), not by a marked render.
	Sibling bool `json:"sibling,omitempty"`
}

type renderedDocument struct {
	Source   string `json:"source,omitempty"` // the template, relative to ROOT when inside it
	Manifest string `json:"manifest"`
}

// valueLeaves are the string defaults of each values.yaml under ROOT that
// the chart (or one of its subcharts) reads, in file order.
func valueLeaves(chart *helmchart.Chart, directories map[string]string, overlay string) []leaf {
	var found []leaf
	read := func(c *helmchart.Chart, file string, keep func(string) bool) {
		rel, ok := inside(file)
		if !ok {
			return
		}
		data, err := os.ReadFile(file)
		if err != nil {
			return
		}
		var document yaml.Node
		if yaml.Unmarshal(data, &document) == nil && len(document.Content) == 1 {
			walkValues(document.Content[0], nil, func(path []interface{}, node *yaml.Node) {
				if keep(dotted(path)) {
					found = append(found, leaf{c, c.ChartFullPath(), path, rel, node.Line, dotted(path), node.Value})
				}
			})
		}
	}
	// The overlay's values (a chart-testing values file) stand over the
	// chart's own at the same path.
	over := map[string]bool{}
	if overlay != "" {
		read(chart, overlay, func(key string) bool { over[key] = true; return true })
	}
	var visit func(c *helmchart.Chart)
	visit = func(c *helmchart.Chart) {
		if dir, ok := directories[c.ChartFullPath()]; ok {
			read(c, filepath.Join(dir, "values.yaml"), func(key string) bool {
				if c != chart {
					return true
				}
				for prefix := range over {
					if key == prefix || strings.HasPrefix(key, prefix+".") || strings.HasPrefix(key, prefix+"[") ||
						strings.HasPrefix(prefix, key+".") || strings.HasPrefix(prefix, key+"[") {
						return false
					}
				}
				return true
			})
		}
		for _, d := range c.Dependencies() {
			visit(d)
		}
	}
	visit(chart)
	return found
}

func walkValues(node *yaml.Node, path []interface{}, emit func([]interface{}, *yaml.Node)) {
	switch node.Kind {
	case yaml.MappingNode:
		for i := 0; i+1 < len(node.Content); i += 2 {
			key := node.Content[i].Value
			walkValues(node.Content[i+1], append(append([]interface{}{}, path...), key), emit)
		}
	case yaml.SequenceNode:
		for i, item := range node.Content {
			walkValues(item, append(append([]interface{}{}, path...), i), emit)
		}
	case yaml.ScalarNode:
		if node.Tag == "!!str" && node.Value != "" {
			emit(path, node)
		}
	}
}

func dotted(path []interface{}) string {
	var b strings.Builder
	for _, p := range path {
		switch v := p.(type) {
		case int:
			fmt.Fprintf(&b, "[%d]", v)
		case string:
			if b.Len() > 0 {
				b.WriteByte('.')
			}
			b.WriteString(v)
		}
	}
	return b.String()
}

// mark sets the value at path, in a copy of values, to its text in markers.
func mark(values interface{}, path []interface{}, id int) (interface{}, bool) {
	if len(path) == 0 {
		text, ok := values.(string)
		if !ok {
			return values, false
		}
		// Whitespace around the text stays outside the markers, so a
		// value written with nindent keeps its lines.
		core := strings.TrimSpace(text)
		if core == "" {
			return values, false
		}
		at := strings.Index(text, core)
		return text[:at] + markOpen + strconv.Itoa(id) + markMid + core + markClose + text[at+len(core):], true
	}
	switch v := values.(type) {
	case map[string]interface{}:
		key, ok := path[0].(string)
		if !ok {
			return values, false
		}
		child, present := v[key]
		if !present {
			return values, false
		}
		marked, ok := mark(child, path[1:], id)
		if !ok {
			return values, false
		}
		out := make(map[string]interface{}, len(v))
		for k, x := range v {
			out[k] = x
		}
		out[key] = marked
		return out, true
	case []interface{}:
		index, ok := path[0].(int)
		if !ok || index >= len(v) {
			return values, false
		}
		marked, ok := mark(v[index], path[1:], id)
		if !ok {
			return values, false
		}
		out := append([]interface{}{}, v...)
		out[index] = marked
		return out, true
	}
	return values, false
}

// splitDocuments are a release manifest's documents in order.
func splitDocuments(manifest string) []string {
	parts := releaseutil.SplitManifests(manifest)
	keys := make([]string, 0, len(parts))
	for k := range parts {
		keys = append(keys, k)
	}
	sort.Sort(releaseutil.BySplitManifestsOrder(keys))
	out := make([]string, len(keys))
	for i, k := range keys {
		out[i] = parts[k]
	}
	return out
}

var digest = regexp.MustCompile(`^[0-9a-f]{32,128}$`)

// sameDocument is whether a document rendered with values marked holds the
// data of the plain render: equal YAML values once the markers are taken
// out of every key and string (a quoted string may write them as escapes),
// where text that is itself a YAML mapping or list (a ConfigMap's config
// file) compares by its data too, as toYaml folds long lines where their
// length puts them, and two hex digests of one length are taken as equal
// (a checksum annotation over text that held markers).
func sameDocument(marked, plain string) bool {
	var x, y interface{}
	if yaml.Unmarshal([]byte(marked), &x) != nil || yaml.Unmarshal([]byte(plain), &y) != nil {
		return false
	}
	return sameValue(unmarked(x), y, 0)
}

// unmarked is a parsed value with the markers taken out of its text.
func unmarked(value interface{}) interface{} {
	switch v := value.(type) {
	case map[string]interface{}:
		out := make(map[string]interface{}, len(v))
		for k, x := range v {
			out[stripMarkers(k)] = unmarked(x)
		}
		return out
	case []interface{}:
		out := make([]interface{}, len(v))
		for i, x := range v {
			out[i] = unmarked(x)
		}
		return out
	case string:
		return stripMarkers(v)
	}
	return value
}

func sameValue(x, y interface{}, depth int) bool {
	switch a := x.(type) {
	case map[string]interface{}:
		b, ok := y.(map[string]interface{})
		if !ok || len(a) != len(b) {
			return false
		}
		for k, v := range a {
			w, ok := b[k]
			if !ok || !sameValue(v, w, depth) {
				return false
			}
		}
		return true
	case []interface{}:
		b, ok := y.([]interface{})
		if !ok || len(a) != len(b) {
			return false
		}
		for i := range a {
			if !sameValue(a[i], b[i], depth) {
				return false
			}
		}
		return true
	case string:
		b, ok := y.(string)
		if !ok {
			return false
		}
		if a == b {
			return true
		}
		if len(a) == len(b) && digest.MatchString(a) && digest.MatchString(b) {
			return true
		}
		if depth < 2 && strings.Contains(a, "\n") && strings.Contains(b, "\n") {
			var p, q interface{}
			if yaml.Unmarshal([]byte(a), &p) == nil && yaml.Unmarshal([]byte(b), &q) == nil {
				switch p.(type) {
				case map[string]interface{}, []interface{}:
					return sameValue(p, q, depth+1)
				}
			}
		}
		return false
	}
	return fmt.Sprint(x) == fmt.Sprint(y)
}

func stripMarkers(text string) string {
	return markers.ReplaceAllString(text, "")
}

// span is where a value's text lies in a field's text (markers taken out).
type span struct{ start, end int }

// fieldSpans is what the renders found of one rendered field.
type fieldSpans struct {
	document int
	path     []interface{}
	key      bool
	length   int          // the field's text length
	values   map[int]span // leaf id -> span
}

// harvest records the marked fields of one document into origins.
func harvest(index int, text string, origins map[string]*fieldSpans) {
	var document yaml.Node
	if yaml.Unmarshal([]byte(text), &document) != nil || len(document.Content) != 1 {
		return
	}
	record := func(path []interface{}, scalar string, key bool) {
		if !strings.Contains(scalar, markOpen) {
			return
		}
		id := fmt.Sprintf("%d\x00%v\x00%v", index, path, key)
		found := origins[id]
		if found == nil {
			found = &fieldSpans{index, path, key, len(stripMarkers(scalar)), map[int]span{}}
			origins[id] = found
		}
		type open struct{ id, start int }
		var stack []open
		position, last := 0, 0
		for _, m := range markers.FindAllStringSubmatchIndex(scalar, -1) {
			position += m[0] - last
			last = m[1]
			if m[2] >= 0 {
				leafID, _ := strconv.Atoi(scalar[m[2]:m[3]])
				stack = append(stack, open{leafID, position})
			} else if len(stack) > 0 {
				top := stack[len(stack)-1]
				stack = stack[:len(stack)-1]
				if _, seen := found.values[top.id]; !seen {
					found.values[top.id] = span{top.start, position}
				}
			}
		}
	}
	var walk func(node *yaml.Node, path []interface{})
	walk = func(node *yaml.Node, path []interface{}) {
		switch node.Kind {
		case yaml.MappingNode:
			for i := 0; i+1 < len(node.Content); i += 2 {
				child := append(append([]interface{}{}, path...), stripMarkers(node.Content[i].Value))
				record(child, node.Content[i].Value, true)
				walk(node.Content[i+1], child)
			}
		case yaml.SequenceNode:
			for i, item := range node.Content {
				walk(item, append(append([]interface{}{}, path...), i))
			}
		case yaml.ScalarNode:
			record(path, node.Value, false)
		}
	}
	walk(document.Content[0], nil)
}

// provenance finds the values behind the fields of the documents of a
// plain render. load gives a fresh copy of the chart (rendering changes a
// chart's dependencies), render its manifest. The search splits the
// values in halves wherever a document renders differently, rendering the
// halves concurrently; what every render that leaves a document as it was
// shows of it is kept. It returns the fields found and the documents some
// render could not settle within the budget.
func provenance(
	load func() (*helmchart.Chart, map[string]string, error),
	render func(*helmchart.Chart) (string, error),
	documents []string,
	overlay string,
) ([]fieldOrigin, []int) {
	chart, directories, err := load()
	if err != nil {
		return nil, nil
	}
	leaves := valueLeaves(chart, directories, overlay)
	if len(leaves) == 0 {
		return nil, nil
	}
	var lock sync.Mutex
	origins := map[string]*fieldSpans{}
	unsettled := map[int]bool{}
	renders := 0
	workers := make(chan struct{}, runtime.NumCPU())
	// try renders with the given leaves marked, harvests the documents
	// among pending that render as the plain render does and returns the
	// others.
	try := func(ids []int, pending []int) []int {
		workers <- struct{}{}
		defer func() { <-workers }()
		c, _, err := load()
		if err != nil {
			return pending
		}
		byChart := map[string]*helmchart.Chart{}
		var index func(*helmchart.Chart)
		index = func(x *helmchart.Chart) {
			byChart[x.ChartFullPath()] = x
			for _, d := range x.Dependencies() {
				index(d)
			}
		}
		index(c)
		for _, id := range ids {
			l := leaves[id]
			if target := byChart[l.where]; target != nil {
				if marked, ok := mark(map[string]interface{}(target.Values), l.path, id); ok {
					target.Values = marked.(map[string]interface{})
				}
			}
		}
		manifest, err := render(c)
		if err != nil {
			debugf("%d values: %v", len(ids), err)
			return pending
		}
		marked := splitDocuments(manifest)
		if len(marked) != len(documents) {
			return pending
		}
		var failed []int
		lock.Lock()
		defer lock.Unlock()
		for _, d := range pending {
			if sameDocument(marked[d], documents[d]) {
				harvest(d, marked[d], origins)
			} else {
				failed = append(failed, d)
			}
		}
		debugf("%d values: %d of %d documents differ", len(ids), len(failed), len(pending))
		return failed
	}
	var search func(ids []int, pending []int, wait *sync.WaitGroup)
	search = func(ids []int, pending []int, wait *sync.WaitGroup) {
		defer wait.Done()
		lock.Lock()
		over := renders >= renderBudget
		if !over {
			renders++
		}
		lock.Unlock()
		if over {
			lock.Lock()
			for _, d := range pending {
				unsettled[d] = true
			}
			lock.Unlock()
			return
		}
		failed := try(ids, pending)
		if len(failed) == 0 || len(ids) == 1 {
			return
		}
		half := len(ids) / 2
		wait.Add(2)
		go search(ids[:half], failed, wait)
		go search(ids[half:], failed, wait)
	}
	all := make([]int, len(leaves))
	for i := range all {
		all[i] = i
	}
	pending := make([]int, len(documents))
	for i := range pending {
		pending[i] = i
	}
	var wait sync.WaitGroup
	wait.Add(1)
	search(all, pending, &wait)
	wait.Wait()
	keys := make([]string, 0, len(origins))
	for k, o := range origins {
		if len(o.values) > 0 {
			keys = append(keys, k)
		}
	}
	sort.Slice(keys, func(i, j int) bool {
		a, b := origins[keys[i]], origins[keys[j]]
		if a.document != b.document {
			return a.document < b.document
		}
		return keys[i] < keys[j]
	})
	out := make([]fieldOrigin, 0, len(keys))
	for _, k := range keys {
		o := origins[k]
		ids := make([]int, 0, len(o.values))
		for id := range o.values {
			ids = append(ids, id)
		}
		// Outermost first: by start, then the longer span.
		sort.Slice(ids, func(i, j int) bool {
			a, b := o.values[ids[i]], o.values[ids[j]]
			if a.start != b.start {
				return a.start < b.start
			}
			if a.end != b.end {
				return a.end > b.end
			}
			return ids[i] < ids[j]
		})
		covered, reach := 0, 0
		refs := make([]valueRef, 0, len(ids))
		for _, id := range ids {
			l, s := leaves[id], o.values[id]
			refs = append(refs, valueRef{l.file, l.line, l.key})
			if s.start > reach {
				reach = s.start
			}
			if s.end > reach {
				covered += s.end - reach
				reach = s.end
			}
		}
		out = append(out, fieldOrigin{o.document, o.path, o.key, refs, covered < o.length, false})
	}
	out = append(out, siblings(out, leaves, documents)...)
	sort.SliceStable(out, func(i, j int) bool { return out[i].Document < out[j].Document })
	var left []int
	for d := range unsettled {
		left = append(left, d)
	}
	sort.Ints(left)
	return out, left
}

func union(a, b []int) []int {
	seen := map[int]bool{}
	var out []int
	for _, x := range append(append([]int{}, a...), b...) {
		if !seen[x] {
			seen[x] = true
			out = append(out, x)
		}
	}
	sort.Ints(out)
	return out
}

var sourceLine = regexp.MustCompile(`(?m)^# Source: (.+)$`)

// documentSource is the template a rendered document came from, relative
// to ROOT when the chart is inside it ("" when Helm wrote no Source line).
func documentSource(text string, chart *helmchart.Chart, directories map[string]string) string {
	m := sourceLine.FindStringSubmatch(text)
	if m == nil {
		return ""
	}
	written := strings.TrimSpace(m[1])
	// chartname/charts/sub/templates/x.yaml: the deepest chart whose
	// full path (without the leading slash Helm omits) prefixes it.
	best, rest := "", ""
	for full, dir := range directories {
		prefix := strings.TrimPrefix(full, "/") + "/"
		if strings.HasPrefix(written, prefix) && len(prefix) > len(best) {
			best, rest = prefix, filepath.Join(dir, strings.TrimPrefix(written, prefix))
		}
	}
	if best != "" {
		if rel, ok := inside(rest); ok {
			return rel
		}
	}
	return written
}

func debugf(format string, args ...interface{}) {
	if os.Getenv("DEEPTHOUGHT_DEPLOYFACTS_DEBUG") != "" {
		fmt.Fprintf(os.Stderr, format+"\n", args...)
	}
}

// siblings adds the fields a marked render cannot trace because the
// template compares them (a chart that merges env lists by name): in a
// rendered list item (a mapping inside a list) whose traced fields are
// each wholly one value, all of the same values mapping P (P.value gives
// value), a field G that nothing traced takes P.G when that value's text is
// the field's text.
func siblings(found []fieldOrigin, leaves []leaf, documents []string) []fieldOrigin {
	byKey := map[string]int{}
	for i, l := range leaves {
		byKey[l.file+"\x00"+l.key] = i
	}
	type item struct {
		document int
		parent   string
	}
	traced := map[string]bool{}
	parents := map[item]map[string]bool{} // values mapping keys, by file
	for _, o := range found {
		traced[fmt.Sprintf("%d\x00%v\x00%v", o.Document, o.Path, o.Key)] = true
		n := len(o.Path)
		if o.Key || o.Partial || len(o.Values) != 1 || n < 2 {
			continue
		}
		if _, ok := o.Path[n-2].(int); !ok {
			continue
		}
		field, ok := o.Path[n-1].(string)
		ref := o.Values[0]
		if !ok || !strings.HasSuffix(ref.Key, "."+field) {
			continue
		}
		at := item{o.Document, fmt.Sprint(o.Path[:n-1])}
		if parents[at] == nil {
			parents[at] = map[string]bool{}
		}
		parents[at][ref.File+"\x00"+strings.TrimSuffix(ref.Key, "."+field)] = true
	}
	var out []fieldOrigin
	for index, text := range documents {
		var document yaml.Node
		if yaml.Unmarshal([]byte(text), &document) != nil || len(document.Content) != 1 {
			continue
		}
		var walk func(node *yaml.Node, path []interface{})
		walk = func(node *yaml.Node, path []interface{}) {
			switch node.Kind {
			case yaml.MappingNode:
				if p := parents[item{index, fmt.Sprint(path)}]; len(p) == 1 && len(path) > 0 {
					if _, isItem := path[len(path)-1].(int); isItem {
						var parent string
						for k := range p {
							parent = k
						}
						for i := 0; i+1 < len(node.Content); i += 2 {
							key, value := node.Content[i].Value, node.Content[i+1]
							child := append(append([]interface{}{}, path...), key)
							if value.Kind != yaml.ScalarNode || traced[fmt.Sprintf("%d\x00%v\x00%v", index, child, false)] {
								continue
							}
							id, ok := byKey[parent+"."+key]
							if ok && leaves[id].text == value.Value {
								l := leaves[id]
								out = append(out, fieldOrigin{index, child, false, []valueRef{{l.file, l.line, l.key}}, false, true})
							}
						}
					}
				}
				for i := 0; i+1 < len(node.Content); i += 2 {
					walk(node.Content[i+1], append(append([]interface{}{}, path...), node.Content[i].Value))
				}
			case yaml.SequenceNode:
				for i, x := range node.Content {
					walk(x, append(append([]interface{}{}, path...), i))
				}
			}
		}
		walk(document.Content[0], nil)
	}
	return out
}
