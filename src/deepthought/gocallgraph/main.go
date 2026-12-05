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
// column (its name) and the callee's name. Only edges whose call site and
// callee are both in files under ROOT are printed, sorted and without
// repeats. A package that does not load or type-check prints its errors and
// exits with status 1, as callgraph does.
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
	"fmt"
	"go/ast"
	"go/token"
	"go/types"
	"os"
	"path/filepath"
	"runtime"
	"runtime/debug"
	"sort"
	"strings"
	"sync"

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
	if len(os.Args) < 3 {
		fmt.Fprintln(os.Stderr, "usage: gocallgraph ROOT PACKAGE...")
		os.Exit(2)
	}
	if err := run(os.Args[1], os.Args[2:]); err != nil {
		fmt.Fprintf(os.Stderr, "gocallgraph: %s\n", err)
		os.Exit(1)
	}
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
	initial, err := packages.Load(cfg, args...)
	if err != nil {
		return err
	}
	if packages.PrintErrors(initial) > 0 {
		return fmt.Errorf("packages contain errors")
	}
	var programs []program
	if os.Getenv("GOCALLGRAPH_EACH") == "1" {
		programs, err = eachProgram(initial, args)
		if err != nil {
			return err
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
	out := bufio.NewWriter(os.Stdout)
	if programs == nil {
		for _, line := range programEdges(prog, pkgs, ssautil.AllFunctions(prog), inside) {
			out.WriteString(line)
			out.WriteByte('\n')
		}
		return out.Flush()
	}
	for _, program := range programs {
		var members []*ssa.Package
		for _, p := range program.initial {
			members = append(members, prog.Package(p))
		}
		lines := programEdges(prog, members, programFunctions(prog, program.closure), inside)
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
	var roots []*ssa.Function
	for _, p := range pkgs {
		if p != nil && p.Pkg.Name() == "main" && p.Func("main") != nil {
			roots = append(roots, p.Func("init"), p.Func("main"))
		}
	}
	var reached map[string]bool
	if len(roots) > 0 {
		result := rta.Analyze(roots, false)
		reached = rtaDynamicEdges(prog, result, inside)
		result = nil
		debug.FreeOSMemory()
	}
	found := dynamicEdges(prog.Fset, vta.CallGraph(functions, nil), inside)
	if reached != nil {
		for edge := range found {
			if !reached[edge] {
				delete(found, edge)
			}
		}
	}
	lines := make([]string, 0, len(found))
	for edge := range found {
		lines = append(lines, edge)
	}
	sort.Strings(lines)
	return lines
}

// dynamicEdges is the set of the graph's dynamic calls (a call site with no
// static callee) whose site and callee are in files under the root, after
// synthetic nodes are deleted as callgraph deletes them, each formatted as
// one output line.
func dynamicEdges(fset *token.FileSet, cg *callgraph.Graph, inside func(string) bool) map[string]bool {
	cg.DeleteSyntheticNodes()
	found := make(map[string]bool)
	callgraph.GraphVisitEdges(cg, func(edge *callgraph.Edge) error {
		if edge.Site == nil || edge.Site.Common().StaticCallee() != nil {
			return nil
		}
		site := fset.Position(edge.Pos())
		callee := fset.Position(edge.Callee.Func.Pos())
		if !inside(site.Filename) || !inside(callee.Filename) {
			return nil
		}
		found[fmt.Sprintf("%s\t%d\t%d\t%s\t%d\t%d\t%s",
			site.Filename, site.Line, site.Column,
			callee.Filename, callee.Line, callee.Column,
			edge.Callee.Func.Name())] = true
		return nil
	})
	return found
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

// rtaDynamicEdges is what dynamicEdges gives for RTA's call graph, without
// building that graph: rta.Analyze's call graph holds an edge for every
// static call of every reachable function, most of the run's memory on a
// large program, and none of them is printed. Its dynamic edges are
// derived as rta.Analyze derives them: a call through a function value in a
// reachable function reaches each address-taken reachable function of an
// identical signature, and an invoke reaches the method each runtime type
// implementing the interface has for it. A callee DeleteSyntheticNodes
// would delete (a wrapper without syntax) is replaced by the functions it
// reaches in turn, as that inlining does.
func rtaDynamicEdges(prog *ssa.Program, result *rta.Result, inside func(string) bool) map[string]bool {
	bySignature := new(typeutil.Map)
	for fn, info := range result.Reachable {
		if info.AddrTaken {
			list, _ := bySignature.At(fn.Signature).([]*ssa.Function)
			bySignature.Set(fn.Signature, append(list, fn))
		}
	}
	var concrete []types.Type
	result.RuntimeTypes.Iterate(func(T types.Type, _ any) {
		if !types.IsInterface(T) {
			concrete = append(concrete, T)
		}
	})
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
		found, ok := implementations.At(I).([]types.Type)
		if !ok {
			found = []types.Type{}
			for _, C := range concrete {
				if types.Implements(C, I) {
					found = append(found, C)
				}
			}
			implementations.Set(I, found)
		}
		callees := make([]*ssa.Function, 0, len(found))
		for _, C := range found {
			callees = append(callees, prog.LookupMethod(C, common.Method.Pkg(), common.Method.Name()))
		}
		return callees
	}
	// Kept by DeleteSyntheticNodes: functions with syntax, and package
	// initializers.
	kept := func(fn *ssa.Function) bool {
		return fn.Syntax() != nil || (fn.Pkg != nil && fn.Pkg.Func("init") == fn)
	}
	resolved := map[*ssa.Function][]*ssa.Function{}
	var resolve func(fn *ssa.Function) []*ssa.Function
	resolve = func(fn *ssa.Function) []*ssa.Function {
		if kept(fn) {
			return []*ssa.Function{fn}
		}
		if found, ok := resolved[fn]; ok {
			return found
		}
		resolved[fn] = nil // a cycle of wrappers reaches nothing more
		seen := map[*ssa.Function]bool{}
		var found []*ssa.Function
		for _, block := range fn.Blocks {
			for _, instr := range block.Instrs {
				site, ok := instr.(ssa.CallInstruction)
				if !ok {
					continue
				}
				for _, callee := range targets(site) {
					for _, real := range resolve(callee) {
						if !seen[real] {
							seen[real] = true
							found = append(found, real)
						}
					}
				}
			}
		}
		resolved[fn] = found
		return found
	}
	edges := make(map[string]bool)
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
				at := prog.Fset.Position(site.Pos())
				if !inside(at.Filename) {
					continue
				}
				for _, callee := range targets(site) {
					for _, real := range resolve(callee) {
						to := prog.Fset.Position(real.Pos())
						if !inside(to.Filename) {
							continue
						}
						edges[fmt.Sprintf("%s\t%d\t%d\t%s\t%d\t%d\t%s",
							at.Filename, at.Line, at.Column,
							to.Filename, to.Line, to.Column, real.Name())] = true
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
	initial []*types.Package
	closure map[*types.Package]bool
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
		found := program{pattern: pattern, closure: map[*types.Package]bool{}}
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
func programFunctions(prog *ssa.Program, closure map[*types.Package]bool) map[*ssa.Function]bool {
	seen := make(map[*ssa.Function]bool)
	var function func(fn *ssa.Function)
	function = func(fn *ssa.Function) {
		if !seen[fn] {
			seen[fn] = true
			var buf [10]*ssa.Value
			for _, b := range fn.Blocks {
				for _, instr := range b.Instrs {
					for _, op := range instr.Operands(buf[:0]) {
						if fn, ok := (*op).(*ssa.Function); ok {
							function(fn)
						}
					}
				}
			}
		}
	}
	methodsOf := func(T types.Type) {
		if !types.IsInterface(T) {
			mset := prog.MethodSets.MethodSet(T)
			for sel := range mset.Methods() {
				if sel.Obj().(*types.Func).Signature().TypeParams() == nil {
					function(prog.MethodValue(sel))
				}
			}
		}
	}
	for _, pkg := range prog.AllPackages() {
		if !closure[pkg.Pkg] {
			continue
		}
		for _, member := range pkg.Members {
			switch member := member.(type) {
			case *ssa.Function:
				function(member)
			case *ssa.Type:
				// Every package here is loaded from syntax.
				if ast.IsExported(member.Name()) && !types.IsInterface(member.Type()) {
					if named, ok := member.Type().(*types.Named); ok && named.TypeParams() == nil {
						methodsOf(named)
						methodsOf(types.NewPointer(named))
					}
				}
			}
		}
	}
	for _, T := range prog.RuntimeTypes() {
		if madeOf(T, closure, map[types.Type]bool{}) {
			methodsOf(T)
		}
	}
	return seen
}

// madeOf reports whether every named type T mentions is declared in one
// of the closure's packages (or is predeclared).
func madeOf(T types.Type, closure map[*types.Package]bool, seen map[types.Type]bool) bool {
	if seen[T] {
		return true
	}
	seen[T] = true
	switch t := T.(type) {
	case *types.Named:
		if pkg := t.Obj().Pkg(); pkg != nil && !closure[pkg] {
			return false
		}
		for i := 0; i < t.TypeArgs().Len(); i++ {
			if !madeOf(t.TypeArgs().At(i), closure, seen) {
				return false
			}
		}
		return true
	case *types.Alias:
		return madeOf(types.Unalias(t), closure, seen)
	case *types.Pointer:
		return madeOf(t.Elem(), closure, seen)
	case *types.Slice:
		return madeOf(t.Elem(), closure, seen)
	case *types.Array:
		return madeOf(t.Elem(), closure, seen)
	case *types.Chan:
		return madeOf(t.Elem(), closure, seen)
	case *types.Map:
		return madeOf(t.Key(), closure, seen) && madeOf(t.Elem(), closure, seen)
	case *types.Struct:
		for i := 0; i < t.NumFields(); i++ {
			if !madeOf(t.Field(i).Type(), closure, seen) {
				return false
			}
		}
		return true
	case *types.Signature:
		return madeOf(t.Params(), closure, seen) && madeOf(t.Results(), closure, seen)
	case *types.Tuple:
		for i := 0; i < t.Len(); i++ {
			if !madeOf(t.At(i).Type(), closure, seen) {
				return false
			}
		}
		return true
	case *types.Interface:
		for i := 0; i < t.NumMethods(); i++ {
			if !madeOf(t.Method(i).Type(), closure, seen) {
				return false
			}
		}
		return true
	}
	return true
}
