// Command gocallgraph prints the dynamic calls of one Go program, as
// golang.org/x/tools/cmd/callgraph would find them with -algo=vta and with
// -algo=rta, keeping the edges both report, in one run.
//
// The packages named on the command line are loaded with their tests
// (packages.LoadAllSyntax, as `callgraph -test`), built once into SSA form
// with generics instantiated, and analyzed twice on that one program:
//
//   - VTA (variable type analysis) over every function of the program, which
//     gives the functions a value of each type flowing to a call site may
//     run, dead code included;
//   - RTA (rapid type analysis) from the init and main functions of the
//     program's main packages (a test binary's among them), which keeps the
//     functions those roots can reach.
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
	"go/token"
	"os"
	"path/filepath"
	"runtime"
	"sort"
	"strings"

	"golang.org/x/tools/go/callgraph"
	"golang.org/x/tools/go/callgraph/rta"
	"golang.org/x/tools/go/callgraph/vta"
	"golang.org/x/tools/go/packages"
	"golang.org/x/tools/go/ssa"
	"golang.org/x/tools/go/ssa/ssautil"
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
		Tests:      true,
	}
	initial, err := packages.Load(cfg, args...)
	if err != nil {
		return err
	}
	if packages.PrintErrors(initial) > 0 {
		return fmt.Errorf("packages contain errors")
	}
	prog, pkgs := ssautil.AllPackages(initial, ssa.InstantiateGenerics)
	prog.Build()

	inside := underRoot(root)
	found := dynamicEdges(prog.Fset, vta.CallGraph(ssautil.AllFunctions(prog), nil), inside)
	runtime.GC()

	var roots []*ssa.Function
	for _, p := range pkgs {
		if p != nil && p.Pkg.Name() == "main" && p.Func("main") != nil {
			roots = append(roots, p.Func("init"), p.Func("main"))
		}
	}
	if len(roots) > 0 {
		reached := dynamicEdges(prog.Fset, rta.Analyze(roots, true).CallGraph, inside)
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
	out := bufio.NewWriter(os.Stdout)
	for _, line := range lines {
		out.WriteString(line)
		out.WriteByte('\n')
	}
	return out.Flush()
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
