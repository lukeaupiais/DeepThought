// Command gocallgraph prints the dynamic calls of one Go program, as
// golang.org/x/tools/cmd/callgraph would find them with -algo=vta and with
// -algo=rta, keeping the edges both report, in one run.
//
// The packages named on the command line are loaded with their tests
// (packages.LoadAllSyntax, as `callgraph -test`; without them when
// GOCALLGRAPH_TESTS=0), built once into SSA form
// with generics instantiated, and analyzed twice on that one program:
//
//   - VTA (variable type analysis) over every function of the program, which
//     gives the functions a value of each type flowing to a call site may
//     run, dead code included;
//   - RTA (rapid type analysis) from the init and main functions of the
//     program's main packages (a test binary's among them), which keeps the
//     functions those roots can reach. Its dynamic edges are derived from
//     its reachable functions and runtime types as rta.Analyze derives them,
//     without the call graph it would build: that graph holds every static
//     call of every reachable function, none of which is printed, and was
//     the largest part of a run's memory.
//
// A dynamic call (through an interface method or a function value) is
// printed when both analyses report it. A program without a main package
// (a library without tests) has no root to reach from: every function may
// be called, and the VTA edges are printed alone.
//
// Each edge is one line of tab-separated fields: the call site's file, line
// and column (its opening parenthesis), then the callee's file, line and
// column (its name), the callee's name, and the type arguments the caller
// and the callee were instantiated with (empty for functions that are not
// instantiations of generic code). Generics are instantiated, so one call
// site in a generic declaration has an edge per instantiation: a generic
// decorator's call to what it wraps reaches, in each instantiation, only
// the handlers of that type. Only edges whose call site and
// callee are both in files under ROOT are printed, sorted and without
// repeats. A package that does not load or type-check prints its errors and
// exits with status 1, as callgraph does. With GOCALLGRAPH_EACH=1 such a
// program fails alone: its section holds those errors, each line after
// "#! ", and the run's other programs are analyzed.
//
// Each package's syntax trees and type-checker maps are freed once its SSA
// form is built, and memory goes back to the system between phases. On
// coder's codersdk/workspacesdk/tunneler (its tests and all they import),
// the peak resident size fell from 8.5 to 6.8 GB under a 4 GB GOMEMLIMIT,
// the run from 557 to 347 seconds, with byte-identical output.
//
// It replaces two callgraph runs (one per algorithm) that each loaded and
// built the same program, then formatted every edge of it, static calls
// included, with a text/template: the load and the SSA build dominate a run,
// and the full edge list of a large program is gigabytes.
//
// Usage: gocallgraph ROOT PACKAGE...
package main

import (
	"bufio"
	"encoding/json"
	"fmt"
	"go/ast"
	"go/token"
	"go/types"
	"math"
	"os"
	"path/filepath"
	"runtime"
	"runtime/debug"
	"runtime/metrics"
	"sort"
	"strings"
	"sync"
	"time"

	"golang.org/x/tools/go/callgraph"
	"golang.org/x/tools/go/callgraph/rta"
	"golang.org/x/tools/go/callgraph/vta"
	"golang.org/x/tools/go/packages"
	"golang.org/x/tools/go/ssa"
	"golang.org/x/tools/go/ssa/ssautil"
	"golang.org/x/tools/go/types/typeutil"
)

func init() {
	// As callgraph: at least four threads for the parallel SSA build.
	if os.Getenv("GOMAXPROCS") == "" {
		n := runtime.NumCPU()
		if n < 4 {
			n = 4
		}
		runtime.GOMAXPROCS(n)
	}
}

func main() {
	go loosenMemoryLimit(debug.SetMemoryLimit(-1))
	if len(os.Args) < 3 {
		fmt.Fprintln(os.Stderr, "usage: gocallgraph ROOT PACKAGE...")
		os.Exit(2)
	}
	if err := run(os.Args[1], os.Args[2:]); err != nil {
		fmt.Fprintf(os.Stderr, "gocallgraph: %s\n", err)
		os.Exit(1)
	}
}

// loosenMemoryLimit lets the heap grow a quarter of the live heap between
// collections (GOGC=25, without the memory limit) while that would take it
// past the Go memory limit (GOMEMLIMIT), and restores the limit when it
// would not. Near the limit the collector runs again as soon as it
// finishes; with the live heap at or above it, it never stops: a
// prometheus batch (4.4 to 4.9 GB live under a 4 GB limit) spent four
// fifths of its CPU collecting, and the heap stood above the limit anyway.
func loosenMemoryLimit(limit int64) {
	if limit == math.MaxInt64 {
		return
	}
	percent := debug.SetGCPercent(-1)
	debug.SetGCPercent(percent)
	sample := []metrics.Sample{{Name: "/gc/heap/live:bytes"}}
	loose := false
	for range time.Tick(100 * time.Millisecond) {
		metrics.Read(sample)
		if sample[0].Value.Kind() != metrics.KindUint64 {
			return
		}
		live := int64(sample[0].Value.Uint64())
		switch over := live+live/4 > limit; {
		case over && !loose:
			debug.SetGCPercent(25)
			debug.SetMemoryLimit(math.MaxInt64)
		case !over && loose:
			debug.SetMemoryLimit(limit)
			debug.SetGCPercent(percent)
		}
		loose = live+live/4 > limit
	}
}

// readOverlay reads a go command overlay file into packages.Config.Overlay.
func readOverlay(name string) (map[string][]byte, error) {
	data, err := os.ReadFile(name)
	if err != nil {
		return nil, err
	}
	var file struct{ Replace map[string]string }
	if err := json.Unmarshal(data, &file); err != nil {
		return nil, fmt.Errorf("overlay %s: %w", name, err)
	}
	overlay := make(map[string][]byte, len(file.Replace))
	for path, source := range file.Replace {
		text, err := os.ReadFile(source)
		if err != nil {
			return nil, err
		}
		overlay[path] = text
	}
	return overlay, nil
}

func run(root string, args []string) error {
	root, err := filepath.EvalSymlinks(root)
	if err != nil {
		return err
	}
	root, err = filepath.Abs(root)
	if err != nil {
		return err
	}
	cfg := &packages.Config{
		Mode:       packages.LoadAllSyntax,
		BuildFlags: []string{"-tags="},
		// GOCALLGRAPH_TESTS=0 loads the packages without their test files:
		// a far smaller program, for one that with them does not fit in
		// memory.
		Tests: os.Getenv("GOCALLGRAPH_TESTS") != "0",
	}
	// GOCALLGRAPH_OVERLAY names a go command overlay file ({"Replace":
	// {path: file}}): source files the repository does not hold, made from
	// its own definitions (Go code generated from .proto files), loaded as
	// if they were in place.
	if name := os.Getenv("GOCALLGRAPH_OVERLAY"); name != "" {
		overlay, err := readOverlay(name)
		if err != nil {
			return err
		}
		cfg.Overlay = overlay
	}
	initial, err := packages.Load(cfg, args...)
	if err != nil {
		return err
	}
	var programs []program
	out := bufio.NewWriter(os.Stdout)
	if os.Getenv("GOCALLGRAPH_EACH") != "1" {
		if packages.PrintErrors(initial) > 0 {
			return fmt.Errorf("packages contain errors")
		}
	} else {
		programs, err = eachProgram(initial, args)
		if err != nil {
			return err
		}
		// A program whose packages do not load or type-check fails alone,
		// with the errors a run of it alone prints, and the others are
		// analyzed: one broken program no longer fails the whole run (and
		// sends each of its programs to a run of its own, every one of
		// them loading what they share again).
		var kept []program
		initial = nil
		for _, program := range programs {
			text := loadErrors(program.members)
			if text == "" {
				kept = append(kept, program)
				initial = append(initial, program.members...)
				continue
			}
			fmt.Fprintf(out, "## %s\n", program.pattern)
			for _, line := range strings.Split(text+"gocallgraph: packages contain errors", "\n") {
				fmt.Fprintf(out, "#! %s\n", line)
			}
		}
		if err := out.Flush(); err != nil {
			return err
		}
		programs = kept
		if len(programs) == 0 {
			return nil
		}
	}
	prog, pkgs := ssautil.AllPackages(initial, ssa.InstantiateGenerics)
	// Each package's syntax trees and type-checker maps are dropped as soon
	// as its SSA form is built: SSA keeps what the analyses read (a
	// function's own syntax node among it), so the whole program's trees
	// and maps never sit in memory beside the whole program's SSA form.
	loaded := map[*types.Package]*packages.Package{}
	packages.Visit(initial, nil, func(p *packages.Package) {
		if p.Types != nil {
			loaded[p.Types] = p
		}
	})
	initial = nil
	all := prog.AllPackages()
	work := make(chan *ssa.Package)
	var wg sync.WaitGroup
	for range runtime.GOMAXPROCS(0) {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for p := range work {
				p.Build()
				if l := loaded[p.Pkg]; l != nil {
					l.Syntax = nil
					l.TypesInfo = nil
				}
			}
		}()
	}
	for _, p := range all {
		work <- p
	}
	close(work)
	wg.Wait()
	loaded = nil
	// Each phase's garbage goes back to the system before the next phase
	// grows: the process's resident peak is then the largest phase, not
	// the sum of what the collector has not yet returned.
	debug.FreeOSMemory()

	inside := underRoot(root)
	if programs == nil {
		for _, line := range programEdges(prog, pkgs, ssautil.AllFunctions(prog), inside) {
			out.WriteString(line)
			out.WriteByte('\n')
		}
		return out.Flush()
	}
	// One VTA over the functions of all the run's programs, instead of
	// one per program over each one's functions: a program's edges are
	// then the shared graph's edges whose caller and callee are both its
	// functions, kept where its own RTA reports them too. VTA only grows
	// with the functions it is given, so this finds every edge the
	// program's own VTA finds; it also keeps an edge whose value reached
	// the call through a function of another program of the run.
	functions := newFunctionSets(prog)
	sets := make([]*bitset, len(programs))
	union := make(map[*ssa.Function]bool)
	for n, program := range programs {
		sets[n] = functions.of(program.closure)
		for fn := range sets[n].members(functions) {
			union[fn] = true
		}
	}
	functions.refs, functions.methods = nil, nil
	shared := sharedEdges(prog.Fset, vta.CallGraph(union, nil), inside)
	union = nil
	debug.FreeOSMemory()
	for n, program := range programs {
		var members []*ssa.Package
		for _, p := range program.initial {
			members = append(members, prog.Package(p))
		}
		set := sets[n]
		lines := programSharedEdges(prog, members, func(fn *ssa.Function) bool {
			return set.has(functions.index[fn])
		}, shared, inside)
		fmt.Fprintf(out, "## %s\n", program.pattern)
		for _, line := range lines {
			out.WriteString(line)
			out.WriteByte('\n')
		}
		if err := out.Flush(); err != nil {
			return err
		}
	}
	return out.Flush()
}

// programEdges is the sorted output lines of the program whose initial
// packages are pkgs and whose functions are functions: VTA's dynamic edges
// over the functions, kept where RTA from the program's main packages
// reports them too.
func programEdges(prog *ssa.Program, pkgs []*ssa.Package, functions map[*ssa.Function]bool, inside func(string) bool) []string {
	found := dynamicEdges(prog.Fset, vta.CallGraph(functions, nil), inside)
	// VTA's graph goes back to the system before RTA's grows.
	debug.FreeOSMemory()
	if reached := rtaEdges(prog, pkgs, found); reached != nil {
		found = reached
	}
	return sortedLines(found)
}

// rtaEdges is the edges of want that RTA reports too, from the init and
// main functions of the program's main packages (a test binary's among
// them); nil for a program without one, which has no root to reach from.
func rtaEdges(prog *ssa.Program, pkgs []*ssa.Package, want map[edge]bool) map[edge]bool {
	var roots []*ssa.Function
	for _, p := range pkgs {
		if p != nil && p.Pkg.Name() == "main" && p.Func("main") != nil {
			roots = append(roots, p.Func("init"), p.Func("main"))
		}
	}
	if len(roots) == 0 {
		return nil
	}
	if len(want) == 0 {
		return map[edge]bool{}
	}
	result := rta.Analyze(roots, false)
	return rtaDynamicEdges(prog, result, want)
}

func sortedLines(found map[edge]bool) []string {
	lines := make([]string, 0, len(found))
	for e := range found {
		lines = append(lines, e.String())
	}
	sort.Strings(lines)
	return lines
}

// A dynamic edge of a run's shared VTA graph: its caller and callee (after
// synthetic nodes are deleted) and its output line.
type sharedEdge struct {
	caller, callee *ssa.Function
	line           edge
}

// sharedEdges is what dynamicEdges gives, with each edge's caller and
// callee kept, so that each program can take its own from it.
func sharedEdges(fset *token.FileSet, cg *callgraph.Graph, inside func(string) bool) []sharedEdge {
	fields := newFieldFunctions(cg)
	cg.DeleteSyntheticNodes()
	seen := make(map[sharedEdge]bool)
	var found []sharedEdge
	callgraph.GraphVisitEdges(cg, func(call *callgraph.Edge) error {
		if line, ok := edgeLine(fset, call, inside); ok && fields.keeps(call) {
			e := sharedEdge{call.Caller.Func, call.Callee.Func, line}
			if !seen[e] {
				seen[e] = true
				found = append(found, e)
			}
		}
		return nil
	})
	return found
}

// programSharedEdges is the sorted output lines of a program of a shared
// run: the shared edges between its functions, kept where its RTA reports
// them too. RTA is asked only about those edges: its work is then
// bounded by the call sites VTA found, not by every dynamic call the
// program reaches.
func programSharedEdges(prog *ssa.Program, pkgs []*ssa.Package, member func(*ssa.Function) bool, shared []sharedEdge, inside func(string) bool) []string {
	found := make(map[edge]bool)
	for _, e := range shared {
		if member(e.caller) && member(e.callee) {
			found[e.line] = true
		}
	}
	if reached := rtaEdges(prog, pkgs, found); reached != nil {
		found = reached
	}
	return sortedLines(found)
}

// dynamicEdges is the set of the graph's dynamic calls (a call site with no
// static callee) whose site and callee are in files under the root, after
// synthetic nodes are deleted as callgraph deletes them, each formatted as
// one output line.
func dynamicEdges(fset *token.FileSet, cg *callgraph.Graph, inside func(string) bool) map[edge]bool {
	fields := newFieldFunctions(cg)
	cg.DeleteSyntheticNodes()
	found := make(map[edge]bool)
	callgraph.GraphVisitEdges(cg, func(call *callgraph.Edge) error {
		if line, ok := edgeLine(fset, call, inside); ok && fields.keeps(call) {
			found[line] = true
		}
		return nil
	})
	return found
}

// An output line of a dynamic call: where its site is, and where and
// what its callee is, with the type arguments of the caller's and the
// callee's instantiations (instance). Two calls at the same place (a
// package and its test variant load a file twice) are one line.
type edge struct {
	site       place
	callee     place
	name       string
	callerArgs string
	calleeArgs string
	end        place
}

// instance is the type arguments a function was instantiated with, as
// full type strings joined by commas; "" for a function that is not an
// instantiation. A function literal has those of the declaration it is
// written in, whose syntax holds it: the graph links calls from
// declarations, so that is the instantiation a call site runs in.
func instance(fn *ssa.Function) string {
	for fn.Parent() != nil {
		fn = fn.Parent()
	}
	args := fn.TypeArgs()
	if len(args) == 0 {
		return ""
	}
	parts := make([]string, len(args))
	for i, t := range args {
		parts[i] = types.TypeString(t, nil)
	}
	return strings.Join(parts, ",")
}

// A position in a file.
type place struct {
	file         string
	line, column int
}

func at(fset *token.FileSet, pos token.Pos) place {
	p := fset.Position(pos)
	return place{p.Filename, p.Line, p.Column}
}

func (e edge) String() string {
	return fmt.Sprintf("%s\t%d\t%d\t%s\t%d\t%d\t%s\t%s\t%s\t%d\t%d",
		e.site.file, e.site.line, e.site.column,
		e.callee.file, e.callee.line, e.callee.column, e.name,
		e.callerArgs, e.calleeArgs, e.end.line, e.end.column)
}

// literalEnd is where a function literal's syntax ends (its closing
// brace), for a callee that is one; the zero place for any other function.
// A literal has no declaration of its own: its code is part of the
// declaration that holds it, and the span says which part.
func literalEnd(fset *token.FileSet, fn *ssa.Function) place {
	if lit, ok := fn.Syntax().(*ast.FuncLit); ok {
		return at(fset, lit.End())
	}
	return place{}
}

// edgeLine is a dynamic call's output line; false for a static call or
// one whose site or callee is outside the root.
func edgeLine(fset *token.FileSet, call *callgraph.Edge, inside func(string) bool) (edge, bool) {
	if call.Site == nil || call.Site.Common().StaticCallee() != nil {
		return edge{}, false
	}
	site := at(fset, call.Pos())
	callee := at(fset, call.Callee.Func.Pos())
	if !inside(site.file) || !inside(callee.file) {
		return edge{}, false
	}
	return edge{site, callee, call.Callee.Func.Name(), instance(call.Caller.Func), instance(call.Callee.Func), literalEnd(fset, call.Callee.Func)}, true
}

// underRoot reports whether a file, with symbolic links resolved, is under
// root; it remembers each file's answer.
func underRoot(root string) func(string) bool {
	known := make(map[string]bool)
	return func(file string) bool {
		if answer, ok := known[file]; ok {
			return answer
		}
		resolved, err := filepath.EvalSymlinks(file)
		answer := err == nil && filepath.IsAbs(resolved) &&
			strings.HasPrefix(resolved, root+string(filepath.Separator))
		known[file] = answer
		return answer
	}
}

// rtaDynamicEdges is the edges of want that dynamicEdges gives for RTA's
// call graph, without building that graph: rta.Analyze's call graph holds
// an edge for every
// static call of every reachable function, most of the run's memory on a
// large program, and none of them is printed. Its dynamic edges are
// derived as rta.Analyze derives them: a call through a function value in a
// reachable function reaches each address-taken reachable function of an
// identical signature, and an invoke reaches the method each runtime type
// implementing the interface has for it. A callee DeleteSyntheticNodes
// would delete (a wrapper without syntax) is replaced by the functions it
// reaches in turn, as that inlining does.
func rtaDynamicEdges(prog *ssa.Program, result *rta.Result, want map[edge]bool) map[edge]bool {
	bySignature := new(typeutil.Map)
	for fn, info := range result.Reachable {
		if info.AddrTaken {
			list, _ := bySignature.At(fn.Signature).([]*ssa.Function)
			bySignature.Set(fn.Signature, append(list, fn))
		}
	}
	// The runtime types having each method: a type implements an
	// interface only if it has each of its methods, so only those having
	// its rarest method are tested.
	having := make(map[string][]types.Type)
	result.RuntimeTypes.Iterate(func(T types.Type, _ any) {
		if types.IsInterface(T) {
			return
		}
		methods := prog.MethodSets.MethodSet(T)
		for i := range methods.Len() {
			id := methods.At(i).Obj().Id()
			having[id] = append(having[id], T)
		}
	})
	// The runtime types implementing each interface, and the methods an
	// invoke of each of its methods reaches, worked out once.
	type implementation struct {
		types   []types.Type
		methods map[*types.Func][]*ssa.Function
	}
	implementations := new(typeutil.Map)
	targets := func(site ssa.CallInstruction) []*ssa.Function {
		common := site.Common()
		if callee := common.StaticCallee(); callee != nil {
			return []*ssa.Function{callee}
		}
		if !common.IsInvoke() {
			list, _ := bySignature.At(common.Signature()).([]*ssa.Function)
			return list
		}
		I := common.Value.Type().Underlying().(*types.Interface)
		found, ok := implementations.At(I).(*implementation)
		if !ok {
			found = &implementation{methods: map[*types.Func][]*ssa.Function{}}
			var candidates []types.Type
			for i := range I.NumMethods() {
				list := having[I.Method(i).Id()]
				if i == 0 || len(list) < len(candidates) {
					candidates = list
				}
			}
			for _, C := range candidates {
				if types.Implements(C, I) {
					found.types = append(found.types, C)
				}
			}
			implementations.Set(I, found)
		}
		callees, ok := found.methods[common.Method]
		if !ok {
			callees = make([]*ssa.Function, 0, len(found.types))
			for _, C := range found.types {
				callees = append(callees, prog.LookupMethod(C, common.Method.Pkg(), common.Method.Name()))
			}
			found.methods[common.Method] = callees
		}
		return callees
	}
	// Kept by DeleteSyntheticNodes: functions with syntax, and package
	// initializers.
	kept := func(fn *ssa.Function) bool {
		return fn.Syntax() != nil || (fn.Pkg != nil && fn.Pkg.Func("init") == fn)
	}
	// What a wrapper reaches is every kept function its calls lead to
	// through other wrappers, as inlining them all gives, whatever order
	// they are met in: a cycle of wrappers (one embedding an interface
	// that another implements) is followed to its end before the answer is
	// kept.
	resolved := map[*ssa.Function][]*ssa.Function{}
	resolve := func(fn *ssa.Function) []*ssa.Function {
		if kept(fn) {
			return []*ssa.Function{fn}
		}
		if found, ok := resolved[fn]; ok {
			return found
		}
		visited := map[*ssa.Function]bool{fn: true}
		seen := map[*ssa.Function]bool{}
		var found []*ssa.Function
		add := func(real *ssa.Function) {
			if !seen[real] {
				seen[real] = true
				found = append(found, real)
			}
		}
		stack := []*ssa.Function{fn}
		for len(stack) > 0 {
			current := stack[len(stack)-1]
			stack = stack[:len(stack)-1]
			for _, block := range current.Blocks {
				for _, instr := range block.Instrs {
					site, ok := instr.(ssa.CallInstruction)
					if !ok {
						continue
					}
					for _, callee := range targets(site) {
						switch done, ok := resolved[callee]; {
						case kept(callee):
							add(callee)
						case ok:
							for _, real := range done {
								add(real)
							}
						case !visited[callee]:
							visited[callee] = true
							stack = append(stack, callee)
						}
					}
				}
			}
		}
		resolved[fn] = found
		return found
	}
	// Only the sites of the wanted edges are followed.
	sites := make(map[place]bool)
	for e := range want {
		sites[e.site] = true
	}
	places := make(map[*ssa.Function]place)
	edges := make(map[edge]bool)
	for fn := range result.Reachable {
		if !kept(fn) {
			continue
		}
		for _, block := range fn.Blocks {
			for _, instr := range block.Instrs {
				site, ok := instr.(ssa.CallInstruction)
				if !ok || site.Common().StaticCallee() != nil {
					continue
				}
				from := at(prog.Fset, site.Pos())
				if !sites[from] {
					continue
				}
				for _, callee := range targets(site) {
					for _, real := range resolve(callee) {
						to, ok := places[real]
						if !ok {
							to = at(prog.Fset, real.Pos())
							places[real] = to
						}
						if e := (edge{from, to, real.Name(), instance(fn), instance(real), literalEnd(prog.Fset, real)}); want[e] {
							edges[e] = true
						}
					}
				}
			}
		}
	}
	return edges
}

// A program of a run that analyzes each named package as its own program
// (GOCALLGRAPH_EACH=1): the pattern naming it, its initial packages (the
// package, its test variants and its test main package) and every package
// it loads.
type program struct {
	pattern string
	members []*packages.Package
	initial []*types.Package
	closure map[*types.Package]bool
}

// loadErrors is what packages.PrintErrors prints for a run of the program
// whose initial packages are members alone: each error of a package it
// loads, dependencies first, and each module error once; "" when it has
// none.
func loadErrors(members []*packages.Package) string {
	var text strings.Builder
	modules := map[*packages.Module]bool{}
	for p := range packages.Postorder(members) {
		for _, err := range p.Errors {
			fmt.Fprintln(&text, err)
		}
		if m := p.Module; m != nil && m.Error != nil && !modules[m] {
			modules[m] = true
			fmt.Fprintln(&text, m.Error.Err)
		}
	}
	return text.String()
}

// eachProgram groups the initial packages of one load of several patterns
// into the programs separate loads of each pattern would give: a package
// with its tests is the package, the package compiled for its tests, its
// external test package and the test main package, whose IDs name the
// package. A pattern no program is in is an error.
func eachProgram(initial []*packages.Package, patterns []string) ([]program, error) {
	// "x", "x [x.test]", "x_test [x.test]" and "x.test" are x's.
	group := func(p *packages.Package) string {
		if i := strings.Index(p.ID, " ["); i >= 0 && strings.HasSuffix(p.ID, ".test]") {
			return strings.TrimSuffix(p.ID[i+2:], ".test]")
		}
		return strings.TrimSuffix(p.ID, ".test")
	}
	dirs := map[string]string{}
	members := map[string][]*packages.Package{}
	for _, p := range initial {
		key := group(p)
		members[key] = append(members[key], p)
		if p.Dir != "" {
			if dir, err := filepath.EvalSymlinks(p.Dir); err == nil {
				dirs[dir] = key
			}
		}
	}
	var programs []program
	for _, pattern := range patterns {
		dir, err := filepath.Abs(pattern)
		if err == nil {
			dir, err = filepath.EvalSymlinks(dir)
		}
		key, ok := dirs[dir]
		if err != nil || !ok {
			return nil, fmt.Errorf("no package loaded for %s", pattern)
		}
		found := program{pattern: pattern, members: members[key], closure: map[*types.Package]bool{}}
		for _, p := range members[key] {
			found.initial = append(found.initial, p.Types)
		}
		packages.Visit(members[key], nil, func(p *packages.Package) {
			found.closure[p.Types] = true
		})
		programs = append(programs, found)
	}
	return programs, nil
}

// programFunctions is what ssautil.AllFunctions gives for a program of the
// packages in closure alone, from a program built of more: the functions
// of those packages, the methods of their exported named types, and the
// methods of the runtime types only those packages' types make up, with
// every function each of them refers to. A runtime type mentioning a type
// of another package is one only that package's code could have made.
//
// functionSets computes it for many closures of one program, reading each
// function's references, and each runtime type's packages and methods,
// once: a run of many programs spent most of a minute walking the same
// functions again for each.
type functionSets struct {
	prog    *ssa.Program
	index   map[*ssa.Function]int
	all     []*ssa.Function
	refs    map[*ssa.Function][]*ssa.Function
	methods map[types.Type][]*ssa.Function
	runtime []runtimeType
}

type runtimeType struct {
	T        types.Type
	packages []*types.Package
}

func newFunctionSets(prog *ssa.Program) *functionSets {
	f := &functionSets{
		prog:    prog,
		index:   make(map[*ssa.Function]int),
		refs:    make(map[*ssa.Function][]*ssa.Function),
		methods: make(map[types.Type][]*ssa.Function),
	}
	for _, T := range prog.RuntimeTypes() {
		f.runtime = append(f.runtime, runtimeType{T, mentioned(T, nil, map[types.Type]bool{})})
	}
	return f
}

func (f *functionSets) id(fn *ssa.Function) int {
	i, ok := f.index[fn]
	if !ok {
		i = len(f.all)
		f.index[fn] = i
		f.all = append(f.all, fn)
	}
	return i
}

func (f *functionSets) referred(fn *ssa.Function) []*ssa.Function {
	refs, ok := f.refs[fn]
	if !ok {
		var buf [10]*ssa.Value
		for _, b := range fn.Blocks {
			for _, instr := range b.Instrs {
				for _, op := range instr.Operands(buf[:0]) {
					if fn, ok := (*op).(*ssa.Function); ok {
						refs = append(refs, fn)
					}
				}
			}
		}
		f.refs[fn] = refs
	}
	return refs
}

func (f *functionSets) methodsOf(T types.Type) []*ssa.Function {
	if types.IsInterface(T) {
		return nil
	}
	list, ok := f.methods[T]
	if !ok {
		mset := f.prog.MethodSets.MethodSet(T)
		for sel := range mset.Methods() {
			if sel.Obj().(*types.Func).Signature().TypeParams() == nil {
				list = append(list, f.prog.MethodValue(sel))
			}
		}
		f.methods[T] = list
	}
	return list
}

// of is programFunctions(closure), as a set of function indexes.
func (f *functionSets) of(closure map[*types.Package]bool) *bitset {
	set := new(bitset)
	var stack []*ssa.Function
	add := func(fn *ssa.Function) {
		if i := f.id(fn); !set.has(i) {
			set.add(i)
			stack = append(stack, fn)
		}
	}
	for _, pkg := range f.prog.AllPackages() {
		if !closure[pkg.Pkg] {
			continue
		}
		for _, member := range pkg.Members {
			switch member := member.(type) {
			case *ssa.Function:
				add(member)
			case *ssa.Type:
				// Every package here is loaded from syntax.
				if ast.IsExported(member.Name()) && !types.IsInterface(member.Type()) {
					if named, ok := member.Type().(*types.Named); ok && named.TypeParams() == nil {
						for _, fn := range f.methodsOf(named) {
							add(fn)
						}
						for _, fn := range f.methodsOf(types.NewPointer(named)) {
							add(fn)
						}
					}
				}
			}
		}
	}
	for _, rt := range f.runtime {
		inside := true
		for _, pkg := range rt.packages {
			if !closure[pkg] {
				inside = false
				break
			}
		}
		if inside {
			for _, fn := range f.methodsOf(rt.T) {
				add(fn)
			}
		}
	}
	for len(stack) > 0 {
		fn := stack[len(stack)-1]
		stack = stack[:len(stack)-1]
		for _, ref := range f.referred(fn) {
			add(ref)
		}
	}
	return set
}

// A set of function indexes.
type bitset struct{ words []uint64 }

func (b *bitset) has(i int) bool {
	return i/64 < len(b.words) && b.words[i/64]&(1<<(i%64)) != 0
}

func (b *bitset) add(i int) {
	for len(b.words) <= i/64 {
		b.words = append(b.words, 0)
	}
	b.words[i/64] |= 1 << (i % 64)
}

func (b *bitset) members(f *functionSets) map[*ssa.Function]bool {
	found := make(map[*ssa.Function]bool)
	for w, word := range b.words {
		for bit := 0; word != 0; bit++ {
			if word&1 != 0 {
				found[f.all[w*64+bit]] = true
			}
			word >>= 1
		}
	}
	return found
}

// mentioned is the packages of the named types T mentions: T is made only
// of a closure's types when each is one of its packages.
func mentioned(T types.Type, found []*types.Package, seen map[types.Type]bool) []*types.Package {
	if seen[T] {
		return found
	}
	seen[T] = true
	switch t := T.(type) {
	case *types.Named:
		if pkg := t.Obj().Pkg(); pkg != nil {
			found = append(found, pkg)
		}
		for i := 0; i < t.TypeArgs().Len(); i++ {
			found = mentioned(t.TypeArgs().At(i), found, seen)
		}
	case *types.Alias:
		found = mentioned(types.Unalias(t), found, seen)
	case *types.Pointer:
		found = mentioned(t.Elem(), found, seen)
	case *types.Slice:
		found = mentioned(t.Elem(), found, seen)
	case *types.Array:
		found = mentioned(t.Elem(), found, seen)
	case *types.Chan:
		found = mentioned(t.Elem(), found, seen)
	case *types.Map:
		found = mentioned(t.Elem(), mentioned(t.Key(), found, seen), seen)
	case *types.Struct:
		for i := 0; i < t.NumFields(); i++ {
			found = mentioned(t.Field(i).Type(), found, seen)
		}
	case *types.Signature:
		found = mentioned(t.Results(), mentioned(t.Params(), found, seen), seen)
	case *types.Tuple:
		for i := 0; i < t.Len(); i++ {
			found = mentioned(t.At(i).Type(), found, seen)
		}
	case *types.Interface:
		for i := 0; i < t.NumMethods(); i++ {
			found = mentioned(t.Method(i).Type(), found, seen)
		}
	}
	return found
}

// Function values held in struct fields. VTA models the elements of all
// slices (and arrays and maps) of one type as one value, so a call of a
// function taken from one field's slice ([]func(uint) error) reaches every
// function stored in any slice of that type. fieldFunctions keeps, per
// struct field of a function type or of a slice, array or map of one, the
// functions the program stores there (through append, a composite
// literal's key or a plain store, and through the parameters of the
// functions that store them, one caller deep); a dynamic call of a value
// read from that field keeps only VTA's callees among them. A field any
// unknown value reaches (a call result, an interface, another field) is
// left to VTA.
type fieldFunctions struct {
	stored  map[*types.Var]map[token.Pos]bool
	unknown map[*types.Var]bool
}

func newFieldFunctions(cg *callgraph.Graph) *fieldFunctions {
	f := &fieldFunctions{map[*types.Var]map[token.Pos]bool{}, map[*types.Var]bool{}}
	for fn := range cg.Nodes {
		if fn == nil {
			continue
		}
		for _, block := range fn.Blocks {
			for _, instr := range block.Instrs {
				store, ok := instr.(*ssa.Store)
				if !ok {
					continue
				}
				field := fieldOf(store.Addr)
				if field == nil || !holdsFunctions(field.Type()) {
					continue
				}
				f.add(cg, field, store.Val, map[ssa.Value]bool{}, 0)
			}
		}
	}
	return f
}

// fieldOf is the struct field an address is (&x.f), or nil.
func fieldOf(v ssa.Value) *types.Var {
	addr, ok := v.(*ssa.FieldAddr)
	if !ok {
		return nil
	}
	pointer, ok := addr.X.Type().Underlying().(*types.Pointer)
	if !ok {
		return nil
	}
	s, ok := pointer.Elem().Underlying().(*types.Struct)
	if !ok || addr.Field >= s.NumFields() {
		return nil
	}
	return s.Field(addr.Field)
}

func holdsFunctions(t types.Type) bool {
	switch u := t.Underlying().(type) {
	case *types.Signature:
		return true
	case *types.Slice:
		_, ok := u.Elem().Underlying().(*types.Signature)
		return ok
	case *types.Array:
		_, ok := u.Elem().Underlying().(*types.Signature)
		return ok
	case *types.Map:
		_, ok := u.Elem().Underlying().(*types.Signature)
		return ok
	}
	return false
}

// functionPos is where the function a value is declared: a bound method
// value is its method.
func functionPos(fn *ssa.Function) token.Pos {
	if obj := fn.Object(); obj != nil {
		return obj.Pos()
	}
	return fn.Pos()
}

func (f *fieldFunctions) add(cg *callgraph.Graph, field *types.Var, v ssa.Value, seen map[ssa.Value]bool, depth int) {
	if v == nil || seen[v] || f.unknown[field] {
		return
	}
	seen[v] = true
	if f.stored[field] == nil {
		f.stored[field] = map[token.Pos]bool{}
	}
	switch x := v.(type) {
	case *ssa.Function:
		f.stored[field][functionPos(x)] = true
	case *ssa.MakeClosure:
		f.stored[field][functionPos(x.Fn.(*ssa.Function))] = true
	case *ssa.Const:
		// nil
	case *ssa.ChangeType:
		f.add(cg, field, x.X, seen, depth)
	case *ssa.UnOp:
		// The field's own value, appended to.
		if x.Op == token.MUL && fieldOf(x.X) == field {
			return
		}
		f.unknown[field] = true
	case *ssa.Slice:
		// append(s, v): the elements stored into the array it slices.
		alloc, ok := x.X.(*ssa.Alloc)
		if !ok {
			f.unknown[field] = true
			return
		}
		for _, ref := range *alloc.Referrers() {
			index, ok := ref.(*ssa.IndexAddr)
			if !ok {
				continue
			}
			for _, use := range *index.Referrers() {
				if store, ok := use.(*ssa.Store); ok && store.Addr == index {
					f.add(cg, field, store.Val, seen, depth)
				}
			}
		}
	case *ssa.Call:
		builtin, ok := x.Call.Value.(*ssa.Builtin)
		if !ok || builtin.Name() != "append" {
			f.unknown[field] = true
			return
		}
		for _, arg := range x.Call.Args {
			f.add(cg, field, arg, seen, depth)
		}
	case *ssa.Parameter:
		// The values the function's callers give the parameter.
		fn := x.Parent()
		node := cg.Nodes[fn]
		index := -1
		for i, p := range fn.Params {
			if p == x {
				index = i
			}
		}
		if node == nil || index < 0 || depth >= 2 || len(node.In) == 0 {
			f.unknown[field] = true
			return
		}
		for _, in := range node.In {
			common := in.Site.Common()
			args := common.Args
			if common.IsInvoke() {
				// The receiver is not among an interface call's Args.
				if index == 0 {
					f.unknown[field] = true
					return
				}
				index--
			}
			if index >= len(args) {
				f.unknown[field] = true
				return
			}
			f.add(cg, field, args[index], seen, depth+1)
		}
	default:
		f.unknown[field] = true
	}
}

// siteField is the field the function a dynamic call runs is read from
// (c.f(x), or an element of c.f in a range or index), or nil.
func siteField(site ssa.CallInstruction) *types.Var {
	common := site.Common()
	if common.IsInvoke() {
		return nil
	}
	v := common.Value
	for i := 0; i < 4; i++ {
		switch x := v.(type) {
		case *ssa.UnOp:
			if x.Op != token.MUL {
				return nil
			}
			if field := fieldOf(x.X); field != nil {
				return field
			}
			v = x.X
		case *ssa.IndexAddr:
			v = x.X
		case *ssa.Index:
			v = x.X
		case *ssa.Lookup:
			v = x.X
		default:
			return nil
		}
	}
	return nil
}

// keeps reports whether the edge is one the field its callee is read from
// allows: true when the call reads no field, or the field's functions are
// not all known.
func (f *fieldFunctions) keeps(edge *callgraph.Edge) bool {
	if f == nil || edge.Site == nil {
		return true
	}
	field := siteField(edge.Site)
	if field == nil || f.unknown[field] || f.stored[field] == nil {
		return true
	}
	return f.stored[field][functionPos(edge.Callee.Func)]
}
