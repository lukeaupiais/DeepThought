// Command gorefactor performs the Go refactorings gopls has no command
// for, type-checked with go/packages and go/types: adding a parameter to
// a function or method (with every method of its interface family and
// every call, through interfaces too), moving a declaration to another
// file of its package, and renaming in a workspace that does not fully
// type-check (gopls refuses to). Imports of each changed file are fixed by
// golang.org/x/tools/imports, as goimports does; other lines keep their
// formatting.
//
// It reads one JSON request on stdin and writes one JSON result on stdout:
// {"files": {path: new content}, "notes": [...]} or {"error": "..."}.
package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"go/ast"
	"go/parser"
	"go/token"
	"go/types"
	"os"
	"path/filepath"
	"sort"
	"strings"

	"golang.org/x/tools/go/packages"
	"golang.org/x/tools/imports"
)

type parameter struct {
	Name   string      `json:"name"`
	Type   string      `json:"type"`
	Value  *string     `json:"value"`
	Index  *int        `json:"index"`
	Values []callValue `json:"values"`
}

// callValue is the argument the calls inside lines First..Last of File
// (relative to the root) pass: a caller's own span.
type callValue struct {
	File  string `json:"file"`
	First int    `json:"first"`
	Last  int    `json:"last"`
	Value string `json:"value"`
}

// valueAt is the argument the call at line of file passes: the value of
// the narrowest caller span holding it, else the value for every call
// (nil for neither). given reports whether it came from a caller span.
func (p parameter) valueAt(file string, line int) (value *string, given bool) {
	width := -1
	for _, v := range p.Values {
		if v.File == file && v.First <= line && line <= v.Last && (width < 0 || v.Last-v.First < width) {
			value, width = &v.Value, v.Last-v.First
		}
	}
	if value != nil {
		return value, true
	}
	return p.Value, false
}

type request struct {
	Op          string    `json:"op"`
	Root        string    `json:"root"`
	File        string    `json:"file"`
	Line        int       `json:"line"`
	Name        string    `json:"name"`
	Parameter   parameter `json:"parameter"`
	Destination string    `json:"destination"`
	NewName     string    `json:"new_name"`
}

type result struct {
	Files map[string]string `json:"files,omitempty"`
	Notes []string          `json:"notes,omitempty"`
	Error string            `json:"error,omitempty"`
}

type edit struct {
	start, end int
	text       string
}

// edits by absolute file name, deduplicated: package variants (a package
// and its test variant) hold the same files.
type changes map[string]map[edit]bool

func (c changes) add(file string, e edit) {
	if c[file] == nil {
		c[file] = map[edit]bool{}
	}
	c[file][e] = true
}

func main() {
	var req request
	out := result{}
	if err := json.NewDecoder(os.Stdin).Decode(&req); err != nil {
		out.Error = err.Error()
	} else if files, notes, err := run(req); err != nil {
		out.Error = err.Error()
	} else {
		out.Files, out.Notes = files, notes
	}
	json.NewEncoder(os.Stdout).Encode(out)
}

func run(req request) (map[string]string, []string, error) {
	root, err := filepath.Abs(req.Root)
	if err != nil {
		return nil, nil, err
	}
	cfg := &packages.Config{
		Mode: packages.NeedName | packages.NeedFiles | packages.NeedCompiledGoFiles | packages.NeedSyntax |
			packages.NeedTypes | packages.NeedTypesInfo | packages.NeedImports |
			packages.NeedDeps,
		Dir:   filepath.Join(root, filepath.Dir(req.File)),
		Tests: true,
	}
	pattern := "all"
	if !inModule(cfg.Dir) {
		// A workspace without go.mod is a GOPATH-era tree: load its
		// folders as packages of their own, as the go command did then.
		cfg.Dir = root
		cfg.Env = append(os.Environ(), "GO111MODULE=off", "GOFLAGS=")
		pattern = "./..."
	}
	pkgs, err := packages.Load(cfg, pattern)
	if err != nil {
		return nil, nil, err
	}
	// Only the packages of the workspace are edited.
	var local []*packages.Package
	seen := map[*packages.Package]bool{}
	packages.Visit(pkgs, nil, func(p *packages.Package) {
		if seen[p] {
			return
		}
		seen[p] = true
		for _, f := range p.CompiledGoFiles {
			if strings.HasPrefix(f, root+string(filepath.Separator)) {
				local = append(local, p)
				return
			}
		}
	})
	target := filepath.Join(root, req.File)
	c := changes{}
	var notes []string
	switch req.Op {
	case "add_parameter":
		notes, err = addParameter(local, target, req, c)
	case "move":
		err = move(local, target, filepath.Join(root, req.Destination), req, c)
	case "rename":
		notes, err = rename(local, target, req, c)
	default:
		err = fmt.Errorf("gorefactor does not perform %s", req.Op)
	}
	if err != nil {
		return nil, notes, err
	}
	files := map[string]string{}
	for file, set := range c {
		src, err := os.ReadFile(file)
		if err != nil && !os.IsNotExist(err) {
			return nil, notes, err
		}
		list := make([]edit, 0, len(set))
		for e := range set {
			list = append(list, e)
		}
		sort.Slice(list, func(i, j int) bool {
			if list[i].start != list[j].start {
				return list[i].start > list[j].start
			}
			return list[i].text > list[j].text
		})
		text := src
		for _, e := range list {
			text = append(append(append([]byte{}, text[:e.start]...), e.text...), text[e.end:]...)
		}
		fixed, err := importsOnly(file, text)
		if err != nil {
			return nil, notes, fmt.Errorf("%s does not parse after the edit: %v", file, err)
		}
		rel, _ := filepath.Rel(root, file)
		files[filepath.ToSlash(rel)] = string(fixed)
	}
	return files, notes, nil
}

// key identifies a declared object across package variants.
func key(fset *token.FileSet, obj types.Object) string {
	switch o := obj.(type) {
	case *types.Func:
		obj = o.Origin()
	case *types.Var:
		obj = o.Origin()
	}
	p := fset.Position(obj.Pos())
	return fmt.Sprintf("%s:%d", p.Filename, p.Offset)
}

func offset(fset *token.FileSet, pos token.Pos) int { return fset.Position(pos).Offset }

// declared finds the declaration named name whose name is on line of file.
func declared(pkgs []*packages.Package, file string, line int, name string) (*packages.Package, types.Object) {
	// The name is on line, or a few lines below when line is where the
	// declaration's doc comment starts.
	short := name[strings.LastIndex(name, ".")+1:]
	var best *packages.Package
	var found types.Object
	nearest := -1
	for _, p := range pkgs {
		for ident, obj := range p.TypesInfo.Defs {
			if obj == nil || ident.Name != short {
				continue
			}
			pos := p.Fset.Position(ident.Pos())
			if pos.Filename != file {
				continue
			}
			gap := pos.Line - line
			if line == 0 {
				gap = 0
			}
			if gap >= 0 && gap <= 20 && (nearest < 0 || gap < nearest) {
				best, found, nearest = p, obj, gap
			}
		}
	}
	return best, found
}

// family is the method and every method it must keep the same signature
// as: the methods of the interfaces it implements or declares, and the
// other workspace types' methods implementing those interfaces.
func family(pkgs []*packages.Package, obj *types.Func) map[string]bool {
	out := map[string]bool{}
	var fset *token.FileSet
	for _, p := range pkgs {
		fset = p.Fset
		break
	}
	out[key(fset, obj)] = true
	sig := obj.Type().(*types.Signature)
	if sig.Recv() == nil {
		return out
	}
	name := obj.Name()
	var ifaces []*types.Interface
	var concrete []types.Type
	for _, p := range pkgs {
		scope := p.Types.Scope()
		for _, n := range scope.Names() {
			tn, ok := scope.Lookup(n).(*types.TypeName)
			if !ok {
				continue
			}
			if it, ok := tn.Type().Underlying().(*types.Interface); ok {
				ifaces = append(ifaces, it)
			} else {
				concrete = append(concrete, tn.Type())
			}
		}
	}
	recv := sig.Recv().Type()
	var mine []*types.Interface
	if it, ok := recv.Underlying().(*types.Interface); ok {
		mine = append(mine, it)
	}
	for _, it := range ifaces {
		if hasMethod(it, name) && (types.Implements(recv, it) || types.Implements(types.NewPointer(recv), it)) {
			mine = append(mine, it)
		}
	}
	for _, it := range mine {
		for i := 0; i < it.NumMethods(); i++ {
			if m := it.Method(i); m.Name() == name {
				out[key(fset, m)] = true
			}
		}
		for _, t := range concrete {
			for _, tt := range []types.Type{t, types.NewPointer(t)} {
				if types.Implements(tt, it) {
					o, _, _ := types.LookupFieldOrMethod(tt, true, nil, name)
					if f, ok := o.(*types.Func); ok {
						out[key(fset, f)] = true
					}
				}
			}
		}
	}
	return out
}

func hasMethod(it *types.Interface, name string) bool {
	for i := 0; i < it.NumMethods(); i++ {
		if it.Method(i).Name() == name {
			return true
		}
	}
	return false
}

func addParameter(pkgs []*packages.Package, file string, req request, c changes) ([]string, error) {
	_, obj := declared(pkgs, file, req.Line, req.Name)
	fn, ok := obj.(*types.Func)
	if !ok {
		return nil, fmt.Errorf("%s on line %d is not a function or method", req.Name, req.Line)
	}
	sig := fn.Type().(*types.Signature)
	count := sig.Params().Len()
	index := count
	if req.Parameter.Index != nil {
		index = *req.Parameter.Index
	}
	if index > count || (sig.Variadic() && index == count) {
		return nil, fmt.Errorf("%s takes %d parameters; a new one cannot go at %d", req.Name, count, index)
	}
	if req.Parameter.Type == "" {
		return nil, fmt.Errorf("a Go parameter needs a type")
	}
	for i := 0; i < count; i++ {
		// The blank name "_" may repeat; any other name may not.
		if req.Parameter.Name != "_" && sig.Params().At(i).Name() == req.Parameter.Name {
			return nil, fmt.Errorf("%s already has %s", req.Name, req.Parameter.Name)
		}
	}
	if req.Parameter.Value == nil && len(req.Parameter.Values) == 0 {
		return nil, fmt.Errorf("Go has no default parameters: existing calls of %s need the value to pass", req.Name)
	}
	members := family(pkgs, fn)
	passed := map[string]bool{}
	var missing []string
	var notes []string
	noted := map[string]bool{}
	for _, pkg := range pkgs {
		fset := pkg.Fset
		for _, f := range pkg.Syntax {
			name := fset.Position(f.Pos()).Filename
			ast.Inspect(f, func(n ast.Node) bool {
				switch n := n.(type) {
				case *ast.FuncDecl:
					if o := pkg.TypesInfo.Defs[n.Name]; o != nil && members[key(fset, o)] {
						declare(fset, name, source(name), n.Type, index, req.Parameter, c)
					}
				case *ast.InterfaceType:
					for _, m := range n.Methods.List {
						for _, id := range m.Names {
							if o := pkg.TypesInfo.Defs[id]; o != nil && members[key(fset, o)] {
								declare(fset, name, source(name), m.Type.(*ast.FuncType), index, req.Parameter, c)
							}
						}
					}
				case *ast.CallExpr:
					id := callee(n.Fun)
					if id == nil {
						return true
					}
					o := pkg.TypesInfo.Uses[id]
					if o == nil || !members[key(fset, o)] {
						return true
					}
					at := index
					if sel, ok := pkg.TypesInfo.Selections[selector(n.Fun)]; ok && sel.Kind() == types.MethodExpr {
						at++ // T.M(recv, ...)
					}
					pos := fset.Position(n.Pos())
					given, chosen := req.Parameter.valueAt(rel(req.Root, pos.Filename), pos.Line)
					if given == nil {
						missing = append(missing, fmt.Sprintf("%s:%d", rel(req.Root, pos.Filename), pos.Line))
						return true
					}
					value := *given
					// A value chosen for this caller is the plan's; the
					// variable a caller already holds stands in only for
					// the value given for every call.
					if !chosen && inScope(pkg, n, req.Parameter) {
						value = req.Parameter.Name
						passed[pos.String()] = true
					}
					if note := pass(fset, name, n, at, value, c); note != "" && !noted[note] {
						noted[note] = true
						notes = append(notes, note)
					}
				}
				return true
			})
			// Uses that are not calls (a method value, a function passed on)
			// change type with the signature.
			for id, o := range pkg.TypesInfo.Uses {
				if o == nil || !members[key(fset, o)] || fset.Position(id.Pos()).Filename != name {
					continue
				}
				if !called(f, id) {
					pos := fset.Position(id.Pos())
					note := fmt.Sprintf("%s:%d: %s is used as a value; its type gains the parameter", rel(req.Root, pos.Filename), pos.Line, id.Name)
					if !noted[note] {
						noted[note] = true
						notes = append(notes, note)
					}
				}
			}
		}
	}
	if len(missing) > 0 {
		sort.Strings(missing)
		return nil, fmt.Errorf("no value for %s at the call(s) at %s", req.Parameter.Name, strings.Join(missing, ", "))
	}
	sort.Strings(notes)
	if len(passed) > 0 {
		notes = append(notes, fmt.Sprintf("%d calls pass the %s they already hold", len(passed), req.Parameter.Name))
	}
	return notes, nil
}

var sources = map[string][]byte{}

func source(file string) []byte {
	if s, ok := sources[file]; ok {
		return s
	}
	s, _ := os.ReadFile(file)
	sources[file] = s
	return s
}

func rel(root, file string) string {
	r, err := filepath.Rel(root, file)
	if err != nil {
		return file
	}
	return filepath.ToSlash(r)
}

func selector(e ast.Expr) *ast.SelectorExpr {
	for {
		switch x := e.(type) {
		case *ast.SelectorExpr:
			return x
		case *ast.IndexExpr:
			e = x.X
		case *ast.IndexListExpr:
			e = x.X
		case *ast.ParenExpr:
			e = x.X
		default:
			return nil
		}
	}
}

func callee(e ast.Expr) *ast.Ident {
	for {
		switch x := e.(type) {
		case *ast.Ident:
			return x
		case *ast.SelectorExpr:
			return x.Sel
		case *ast.IndexExpr:
			e = x.X
		case *ast.IndexListExpr:
			e = x.X
		case *ast.ParenExpr:
			e = x.X
		default:
			return nil
		}
	}
}

func called(f *ast.File, id *ast.Ident) bool {
	found := false
	ast.Inspect(f, func(n ast.Node) bool {
		if call, ok := n.(*ast.CallExpr); ok && callee(call.Fun) == id {
			found = true
		}
		return !found
	})
	return found
}

// declare inserts the parameter into a function type's parameter list.
// Inside a group (a, b int) the names before it keep their type: the
// group is split (a int, x T, b int).
func declare(fset *token.FileSet, file string, src []byte, ft *ast.FuncType, index int, p parameter, c changes) {
	list := ft.Params
	type slot struct {
		pos   token.Pos
		field *ast.Field
		first bool
	}
	var slots []slot
	named := false
	for _, field := range list.List {
		if len(field.Names) == 0 {
			slots = append(slots, slot{field.Pos(), field, true})
			continue
		}
		named = true
		for i, n := range field.Names {
			slots = append(slots, slot{n.Pos(), field, i == 0})
		}
	}
	written := p.Name + " " + p.Type
	if len(slots) > 0 && !named {
		written = p.Type
	}
	var starts []int
	for _, field := range list.List {
		starts = append(starts, offset(fset, field.Pos()))
	}
	sep := separator(src, starts)
	// Next to a parameter of the same type, the new one joins its group
	// ("a, x T"), as gofmt users and gofumpt write adjacent parameters of
	// one type; lists written one parameter a line keep that shape.
	typeOf := func(f *ast.Field) string {
		return string(src[offset(fset, f.Type.Pos()):offset(fset, f.Type.End())])
	}
	if named && !strings.Contains(sep, "\n") {
		if index < len(slots) && typeOf(slots[index].field) == p.Type {
			at := offset(fset, slots[index].pos)
			c.add(file, edit{at, at, p.Name + ", "})
			return
		}
		if index > 0 && index <= len(slots) && typeOf(slots[index-1].field) == p.Type {
			prev := slots[index-1].field
			if index == len(slots) || slots[index].field != prev {
				at := offset(fset, prev.Names[len(prev.Names)-1].End())
				c.add(file, edit{at, at, ", " + p.Name})
				return
			}
		}
	}
	switch {
	case index < len(slots):
		s := slots[index]
		at := offset(fset, s.pos)
		if !s.first {
			// "a, b int" -> "a int, x T, b int": the comma before b stays.
			kind := string(src[offset(fset, s.field.Type.Pos()):offset(fset, s.field.Type.End())])
			comma := bytes.LastIndexByte(src[:at], ',')
			c.add(file, edit{comma, comma, " " + kind})
			sep = ", "
		}
		c.add(file, edit{at, at, written + sep})
	case len(slots) > 0:
		last := list.List[len(list.List)-1]
		at := offset(fset, last.End())
		c.add(file, edit{at, at, sep + written})
	default:
		at := offset(fset, list.Opening) + 1
		c.add(file, edit{at, at, written})
	}
}

// ownLines is the indentation the positions share when each starts a line
// of its own (a list written one item a line), else "" and false.
func ownLines(src []byte, starts []int) (string, bool) {
	indent, set := "", false
	for _, at := range starts {
		lineStart := bytes.LastIndexByte(src[:at], '\n') + 1
		before := string(src[lineStart:at])
		if lineStart == 0 || strings.TrimSpace(before) != "" {
			return "", false
		}
		if set && before != indent {
			return "", false
		}
		indent, set = before, true
	}
	return indent, set
}

func separator(src []byte, starts []int) string {
	if indent, ok := ownLines(src, starts); ok {
		return ",\n" + indent
	}
	return ", "
}

// pass inserts value as argument index of call; it returns a note when it
// cannot (a spread or multi-value argument).
func pass(fset *token.FileSet, file string, call *ast.CallExpr, index int, value string, c changes) string {
	pos := fset.Position(call.Pos())
	if call.Ellipsis.IsValid() && index >= len(call.Args)-1 {
		return fmt.Sprintf("%s:%d: the call spreads a slice into the parameters; pass %s by hand", filepath.Base(pos.Filename), pos.Line, value)
	}
	if index > len(call.Args) {
		return fmt.Sprintf("%s:%d: the call passes a multi-value result; pass %s by hand", filepath.Base(pos.Filename), pos.Line, value)
	}
	var starts []int
	for _, a := range call.Args {
		starts = append(starts, offset(fset, a.Pos()))
	}
	sep := separator(source(file), starts)
	if index < len(call.Args) {
		at := offset(fset, call.Args[index].Pos())
		c.add(file, edit{at, at, value + sep})
		return ""
	}
	if len(call.Args) == 0 {
		at := offset(fset, call.Lparen) + 1
		c.add(file, edit{at, at, value})
		return ""
	}
	at := offset(fset, call.Args[len(call.Args)-1].End())
	c.add(file, edit{at, at, sep + value})
	return ""
}

func move(pkgs []*packages.Package, file, destination string, req request, c changes) error {
	if filepath.Dir(file) != filepath.Dir(destination) {
		return fmt.Errorf("moving a declaration to another package changes its import path and every qualified use; only moves within the package are mechanical")
	}
	if !strings.HasSuffix(destination, ".go") {
		return fmt.Errorf("a Go declaration moves into a .go file")
	}
	var pkg *packages.Package
	var decl ast.Decl
	var fileNode *ast.File
	short := req.Name[strings.LastIndex(req.Name, ".")+1:]
	for _, p := range pkgs {
		for _, f := range p.Syntax {
			if p.Fset.Position(f.Pos()).Filename != file {
				continue
			}
			for _, d := range f.Decls {
				if declares(p.Fset, d, short, req.Line) {
					pkg, decl, fileNode = p, d, f
				}
			}
		}
	}
	if decl == nil {
		return fmt.Errorf("%s is not declared on line %d of %s", req.Name, req.Line, req.File)
	}
	if g, ok := decl.(*ast.GenDecl); ok && len(g.Specs) > 1 {
		return fmt.Errorf("%s is one of several in a grouped declaration; move the group", req.Name)
	}
	fset := pkg.Fset
	src, err := os.ReadFile(file)
	if err != nil {
		return err
	}
	start := decl.Pos()
	if doc := docOf(decl); doc != nil {
		start = doc.Pos()
	}
	a, b := offset(fset, start), offset(fset, decl.End())
	for b < len(src) && src[b] == '\n' {
		b++
	}
	// Drop the blank line the declaration leaves behind.
	for a > 0 && src[a-1] == '\n' && a > 1 && src[a-2] == '\n' {
		a--
	}
	text := strings.TrimRight(string(src[offset(fset, start):offset(fset, decl.End())]), "\n")
	c.add(file, edit{a, b, ""})
	if existing, err := os.ReadFile(destination); err == nil {
		end := len(bytes.TrimRight(existing, "\n"))
		c.add(destination, edit{end, len(existing), "\n\n" + text + "\n"})
	} else {
		header := "package " + fileNode.Name.Name + "\n\n" + text + "\n"
		c.add(destination, edit{0, 0, header})
	}
	return nil
}

func declares(fset *token.FileSet, d ast.Decl, name string, line int) bool {
	at := func(id *ast.Ident) bool {
		at := fset.Position(id.Pos()).Line
		return id.Name == name && (line == 0 || (at >= line && at <= line+20))
	}
	switch d := d.(type) {
	case *ast.FuncDecl:
		return at(d.Name)
	case *ast.GenDecl:
		for _, s := range d.Specs {
			switch s := s.(type) {
			case *ast.TypeSpec:
				if at(s.Name) {
					return true
				}
			case *ast.ValueSpec:
				for _, n := range s.Names {
					if at(n) {
						return true
					}
				}
			}
		}
	}
	return false
}

func docOf(d ast.Decl) *ast.CommentGroup {
	switch d := d.(type) {
	case *ast.FuncDecl:
		return d.Doc
	case *ast.GenDecl:
		return d.Doc
	}
	return nil
}

// rename renames the declaration and every use the type checker binds to
// it, in every workspace package; a method takes the methods it must keep
// matching (its interface family) with it. It works from whatever the
// checker could type, so a workspace with errors still gets the uses in
// the code that checks, and the packages it could not fully check are
// named in a note.
func rename(pkgs []*packages.Package, file string, req request, c changes) ([]string, error) {
	if !token.IsIdentifier(req.NewName) {
		return nil, fmt.Errorf("%q is not a Go identifier", req.NewName)
	}
	_, obj := declared(pkgs, file, req.Line, req.Name)
	if obj == nil {
		return nil, fmt.Errorf("%s is not declared on line %d", req.Name, req.Line)
	}
	var fset *token.FileSet
	for _, p := range pkgs {
		fset = p.Fset
		break
	}
	keys := map[string]bool{key(fset, obj): true}
	if fn, ok := obj.(*types.Func); ok {
		keys = family(pkgs, fn)
	}
	// A name the new one would collide with in the declaring scope.
	if parent := obj.Parent(); parent != nil {
		if other := parent.Lookup(req.NewName); other != nil {
			return nil, fmt.Errorf("%s is already declared in the same scope", req.NewName)
		}
	}
	if fn, ok := obj.(*types.Func); ok {
		if recv := fn.Type().(*types.Signature).Recv(); recv != nil {
			if o, _, _ := types.LookupFieldOrMethod(recv.Type(), true, fn.Pkg(), req.NewName); o != nil {
				return nil, fmt.Errorf("%s already has %s", recv.Type(), req.NewName)
			}
		}
	}
	var broken []string
	for _, p := range pkgs {
		if len(p.Errors) > 0 || len(p.TypeErrors) > 0 {
			broken = append(broken, p.PkgPath)
		}
		for _, m := range []map[*ast.Ident]types.Object{p.TypesInfo.Defs, p.TypesInfo.Uses} {
			for ident, o := range m {
				if o == nil || ident.Name != obj.Name() || !keys[key(p.Fset, o)] {
					continue
				}
				start := offset(p.Fset, ident.Pos())
				c.add(p.Fset.Position(ident.Pos()).Filename, edit{start, start + len(ident.Name), req.NewName})
			}
		}
	}
	var notes []string
	if len(broken) > 0 {
		sort.Strings(broken)
		notes = append(notes, fmt.Sprintf("renamed from partial type information: %s did not fully type-check, so a use in code the checker could not type is not renamed", strings.Join(dedupe(broken), ", ")))
	}
	return notes, nil
}

func dedupe(list []string) []string {
	var out []string
	for i, s := range list {
		if i == 0 || s != list[i-1] {
			out = append(out, s)
		}
	}
	return out
}

// inModule reports whether dir is inside a Go module or workspace.
func inModule(dir string) bool {
	for {
		for _, name := range []string{"go.mod", "go.work"} {
			if _, err := os.Stat(filepath.Join(dir, name)); err == nil {
				return true
			}
		}
		parent := filepath.Dir(dir)
		if parent == dir {
			return false
		}
		dir = parent
	}
}

// importsOnly fixes the imports of text (adds what an edit newly needs,
// drops what it no longer uses) and leaves every other line as it is:
// imports.Process also gofmts the whole file, which would restyle code
// the edit never touched.
func importsOnly(file string, text []byte) ([]byte, error) {
	fixed, err := imports.Process(file, text, nil)
	if err != nil {
		return nil, err
	}
	before, err := importSpan(text)
	if err != nil {
		return nil, err
	}
	after, err := importSpan(fixed)
	if err != nil {
		return nil, err
	}
	was := string(text[before[0]:before[1]])
	now := string(fixed[after[0]:after[1]])
	if strings.Join(strings.Fields(was), " ") == strings.Join(strings.Fields(now), " ") {
		return text, nil
	}
	if before[0] == before[1] {
		now = "\n\n" + now
	}
	out := append([]byte{}, text[:before[0]]...)
	out = append(out, now...)
	return append(out, text[before[1]:]...), nil
}

// importSpan is the byte range of a file's import declarations, or the
// empty range right after its package clause when it has none.
func importSpan(src []byte) ([2]int, error) {
	fset := token.NewFileSet()
	f, err := parser.ParseFile(fset, "", src, parser.ImportsOnly|parser.ParseComments)
	if err != nil {
		return [2]int{}, err
	}
	var start, end int = -1, -1
	for _, d := range f.Decls {
		g, ok := d.(*ast.GenDecl)
		if !ok || g.Tok != token.IMPORT {
			continue
		}
		if start < 0 {
			start = fset.Position(g.Pos()).Offset
		}
		end = fset.Position(g.End()).Offset
	}
	if start < 0 {
		at := fset.Position(f.Name.End()).Offset
		return [2]int{at, at}, nil
	}
	return [2]int{start, end}, nil
}

// inScope reports whether a variable named like the new parameter, of a
// type assignable to it, is in scope at call: such a call passes that
// variable (a caller holding its own ctx passes ctx) instead of the
// value given for calls that have nothing better.
func inScope(pkg *packages.Package, call *ast.CallExpr, p parameter) bool {
	if p.Name == "_" || p.Value != nil && *p.Value == p.Name {
		return false
	}
	scope := pkg.Types.Scope().Innermost(call.Pos())
	if scope == nil {
		return false
	}
	_, obj := scope.LookupParent(p.Name, call.Pos())
	v, ok := obj.(*types.Var)
	if !ok || v.IsField() {
		return false
	}
	want, err := types.Eval(pkg.Fset, pkg.Types, call.Pos(), p.Type)
	if err != nil || !want.IsType() {
		return false
	}
	return types.AssignableTo(v.Type(), want.Type)
}
