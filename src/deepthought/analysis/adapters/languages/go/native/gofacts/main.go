// Command gofacts type-checks the Go packages of one module tree with the
// standard library's go/types and prints, as JSON lines, the facts that the
// data-contracts tool reads from Go:
//
//   - "file": every file the type checker read, with its package name.
//   - "query_builder": a package a call uses that has a SQL query builder's
//     API (queryBuilderShape), by path: a fork of one, whatever its name.
//   - "call": every method call, with its receiver's type, the package
//     declaring the method (also when promoted from an embedded field), the
//     packages of its named result types, and for each of its first three
//     arguments its named type (through pointers and slices) and the string
//     value it has: a constant expression's, that a local variable holds
//     there (followed through assignments, += and branches; see flow), of a
//   - join (operands without a value written as Placeholder) or of sqlx's
//     Rebind.
//     A package variable initialized to a constant string has that value
//     when nothing in the package assigns it or takes its address and it is
//     unexported (or the package is main).
//     An argument that is a []string literal (or a local assigned one once)
//     has the value of each element instead; one that is field F of a local
//     assigned from one call (q, err := ch.QueueDeclare(...); q.Name) names
//     that call's position, result index and F.
//   - "literal": every keyed composite literal of a named struct type
//     declared in another package, with its type and, per key, the value its
//     element has, as for arguments (&x has x's value).
//   - "table_name": every TableName method with no parameters whose body is
//     one return of a constant string.
//   - "constant_method": every method of a module type (any package the
//     module checked, test variants included) with no parameters whose body
//     is one return of a constant string, with the method's name and the
//     string: what a library calls on a value of the type to name it (a
//     job's kind, a table).
//   - "method_return": every call x.M() of a method of a module type (not
//     an interface) without parameters whose body is one return of a
//     string or []string, with the method's position: the caller folds
//     what that return gives in the method's file.
//   - "constant_items": every read of a struct field the module writes
//     once, with a []string literal of constants, with its elements.
//   - "library_env": per function (or file) of the module and package
//     outside the module and the standard library that it calls, each
//     environment variable the package's own source reads with a constant
//     name, at the first call (see libraryEnv).
//   - "argument_types": every call (any package the module checked) passing
//     a value of a module type that has a constant_method, with the named
//     type of each argument that is one.
//   - "model": every named struct type the file declares, with each field's
//     name, tag, whether it is embedded, and how GORM's schema parser would
//     take its type (see gormKind).
//   - "k8s_object": every outermost literal of a Kubernetes API object type
//     (one that embeds TypeMeta in a package declaring GroupName: a
//     Deployment, a Service, a custom resource; see kubernetesObject), as
//     the object serializes to JSON, as far as the source gives it (see
//     objectEval): how an installer or operator written in Go builds the
//     manifests it applies.
//   - "grpc_server": every call of a generated gRPC registration
//     (RegisterXServer(s, v)) or Connect handler constructor
//     (xconnect.NewXHandler(v, ...)), with the static type of v and where
//     the module declares each method of its method set.
//   - "grpc_wire_call": every call whose method a generated stub sends on
//     the wire (see wireContracts), with the "/package.Service/Method"
//     names it sends.
//   - "grpc_server" with Declared "generated": every call passing a value
//     to a generated function's parameter whose interface generated code
//     dispatches wire methods to (see wireContracts).
//   - "instance": every place a file instantiates a generic type or
//     function declared outside the standard library, with its type
//     arguments and the declaration the place is written in (see
//     instances).
//   - "template_read": a field or method a template file reads off the
//     data handed to Execute/ExecuteTemplate (File, Line, Column in the
//     template; Type = owner, Value = member, Path = declaration).
//   - "template_execute": a call running a template file (Path): the call
//     naming the template (ExecuteTemplate) or handing it its data
//     (Execute), outermost through the module's functions; the files of the
//     templates the template calls are run there too.
//   - "error": a package that did not type-check completely; its facts are
//     still printed where go/types could type them.
//
// It builds nothing and runs no code of the module: packages of the module
// are parsed and checked from source, and other imports come from the
// source importer, which reads the module cache (populate it with `go mod
// download`; a missing dependency only leaves its types unknown). Directories
// the go tool ignores (a leading `_` or `.`, testdata, vendor) and nested
// modules are skipped; files are filtered by build constraints for the host
// platform, and test files are checked with their package.
//
// Usage: gofacts ROOT
package main

import (
	"bufio"
	"encoding/json"
	"fmt"
	"go/ast"
	"go/build"
	"go/constant"
	"go/parser"
	"go/token"
	"go/types"
	"io/fs"
	"os"
	"os/exec"
	pathpkg "path"
	"path/filepath"
	"reflect"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"text/template/parse"
)

type namedType struct {
	Package string `json:"package"`
	Name    string `json:"name"`
	File    string `json:"file,omitempty"`
	Line    int    `json:"line,omitempty"`
}

type resultField struct {
	Line   int    `json:"line"`
	Column int    `json:"column"`
	Index  int    `json:"index"`
	Field  string `json:"field"`
}

// rangeVar is the value variable of a range over a function's parameter:
// for _, path := range paths.
type builtField struct {
	Field string `json:"field"`
	Param int    `json:"param"`
	From  string `json:"from,omitempty"`
}

// part is one piece of a value a route is built from: "s" a constant
// string, "p" a parameter of the function (Index; Spread when passed as
// xs...), "f" a struct field (Value its reference), "fn" a module function
// (Value its reference), "?" anything else.
type part struct {
	Kind   string `json:"kind"`
	Value  string `json:"value,omitempty"`
	Index  int    `json:"index,omitempty"`
	Spread bool   `json:"spread,omitempty"`
}

type recordField struct {
	Field string `json:"field"`
	Parts []part `json:"parts"`
}

// paramKind is what a parameter of type t can be in a route: "s" a
// string, "h" a handler (a func or interface, or a slice or map of them),
// "" neither.
func paramKind(t types.Type) string {
	if s, ok := t.Underlying().(*types.Slice); ok {
		t = s.Elem()
	} else if m, ok := t.Underlying().(*types.Map); ok {
		t = m.Elem()
	}
	switch u := t.Underlying().(type) {
	case *types.Basic:
		if u.Kind() == types.String {
			return "s"
		}
	case *types.Signature, *types.Interface:
		return "h"
	}
	return ""
}

// recordShaped says whether a struct can hold a route: a string field and
// a handler field (a func or interface, or a slice or map of them).
func recordShaped(st *types.Struct) bool {
	text, handler := false, false
	for i := 0; i < st.NumFields(); i++ {
		switch paramKind(st.Field(i).Type()) {
		case "s":
			text = true
		case "h":
			handler = true
		}
	}
	return text && handler
}

// servesHTTP says whether values of t (or pointers to it) are net/http
// Handlers: a ServeHTTP(http.ResponseWriter, *http.Request) method.
func servesHTTP(t types.Type) bool {
	set := types.NewMethodSet(types.NewPointer(t))
	sel := set.Lookup(nil, "ServeHTTP")
	if sel == nil {
		return false
	}
	sig, ok := sel.Type().(*types.Signature)
	if !ok || sig.Params().Len() != 2 || sig.Results().Len() != 0 {
		return false
	}
	return types.TypeString(sig.Params().At(0).Type(), nil) == "net/http.ResponseWriter" &&
		types.TypeString(sig.Params().At(1).Type(), nil) == "*net/http.Request"
}

type rangeVar struct {
	Ref   string `json:"ref"`
	Param int    `json:"param"`
}

// builtFields emits a "built" fact for a module function returning a
// struct literal (T{...} or &T{...}) whose fields of library types are set
// from the function's parameters or its receiver's fields
// (&group{grp: grp}, &group{grp: a.grp}): which value of such a field (a
// router a wrapper type holds) a call's result holds.
func builtFields(fd *ast.FuncDecl, fn *types.Func, info *types.Info, objectRef func(types.Object) string, functionRef func(*types.Func) string, where func(token.Pos) (string, int, int), emit func(fact)) {
	sig := fn.Type().(*types.Signature)
	index := map[types.Object]int{}
	for i := 0; i < sig.Params().Len(); i++ {
		index[sig.Params().At(i)] = i
	}
	var receiver types.Object
	if sig.Recv() != nil {
		receiver = sig.Recv()
	}
	out := fact{Kind: "built", Callee: functionRef(fn)}
	if out.Callee == "" {
		return
	}
	seen := map[string]bool{}
	ast.Inspect(fd.Body, func(n ast.Node) bool {
		if _, ok := n.(*ast.FuncLit); ok {
			return false
		}
		ret, ok := n.(*ast.ReturnStmt)
		if !ok {
			return true
		}
		for _, result := range ret.Results {
			e := ast.Unparen(result)
			if u, ok := e.(*ast.UnaryExpr); ok && u.Op == token.AND {
				e = ast.Unparen(u.X)
			}
			literal, ok := e.(*ast.CompositeLit)
			if !ok {
				continue
			}
			for _, element := range literal.Elts {
				kv, ok := element.(*ast.KeyValueExpr)
				if !ok {
					continue
				}
				key, ok := kv.Key.(*ast.Ident)
				if !ok {
					continue
				}
				field, ok := info.Uses[key].(*types.Var)
				if !ok || !field.IsField() {
					continue
				}
				t := field.Type()
				if p, ok := t.(*types.Pointer); ok {
					t = p.Elem()
				}
				named, ok := types.Unalias(t).(*types.Named)
				if !ok || named.Obj().Pkg() == nil {
					continue
				}
				if f, _, _ := where(named.Obj().Pos()); f != "" {
					continue // a module type: not a library's router
				}
				ref := objectRef(field)
				if ref == "" || seen[ref] {
					continue
				}
				switch v := ast.Unparen(kv.Value).(type) {
				case *ast.Ident:
					if i, ok := index[info.Uses[v]]; ok {
						seen[ref] = true
						out.Built = append(out.Built, builtField{Field: ref, Param: i})
					}
				case *ast.SelectorExpr:
					x, ok := ast.Unparen(v.X).(*ast.Ident)
					s := info.Selections[v]
					if ok && receiver != nil && info.Uses[x] == receiver && s != nil && s.Kind() == types.FieldVal {
						if from := objectRef(s.Obj()); from != "" {
							seen[ref] = true
							out.Built = append(out.Built, builtField{Field: ref, Param: -1, From: from})
						}
					}
				}
			}
		}
		return true
	})
	if len(out.Built) > 0 {
		emit(out)
	}
}

// routeRecords emits a "record" fact for each struct literal, in a module
// function, of a module type shaped like a route record (recordShaped):
// the parts each field's value is made of, in terms of the function's
// parameters, fields, constants and module functions. A router that keeps
// its routes as such records and registers them later (for _, r := range
// rr.routes { router.Handle(r.method, r.pattern, r.handlers) }) registers
// a route wherever such a literal is made from a caller's arguments.
func routeRecords(fd *ast.FuncDecl, fn *types.Func, info *types.Info, objectRef func(types.Object) string, functionRef func(*types.Func) string, function func(ast.Expr) string, where func(token.Pos) (string, int, int), emit func(fact)) {
	sig := fn.Type().(*types.Signature)
	index := map[types.Object]int{}
	for i := 0; i < sig.Params().Len(); i++ {
		index[sig.Params().At(i)] = i
	}
	// Each local variable's assignments, in order.
	assigned := map[types.Object][]ast.Node{}
	ast.Inspect(fd.Body, func(n ast.Node) bool {
		switch x := n.(type) {
		case *ast.AssignStmt:
			for i, left := range x.Lhs {
				id, ok := left.(*ast.Ident)
				if !ok {
					continue
				}
				obj := info.Defs[id]
				if obj == nil {
					obj = info.Uses[id]
				}
				if obj == nil {
					continue
				}
				if len(x.Rhs) == len(x.Lhs) {
					assigned[obj] = append(assigned[obj], &ast.AssignStmt{Lhs: []ast.Expr{left}, Tok: x.Tok, Rhs: []ast.Expr{x.Rhs[i]}})
				} else {
					assigned[obj] = append(assigned[obj], nil)
				}
			}
		case *ast.ValueSpec:
			for i, name := range x.Names {
				obj := info.Defs[name]
				if obj == nil {
					continue
				}
				if i < len(x.Values) {
					assigned[obj] = append(assigned[obj], &ast.AssignStmt{Lhs: []ast.Expr{name}, Tok: token.DEFINE, Rhs: []ast.Expr{x.Values[i]}})
				} else {
					assigned[obj] = append(assigned[obj], &ast.AssignStmt{Lhs: []ast.Expr{name}, Tok: token.DEFINE})
				}
			}
		case *ast.UnaryExpr:
			if x.Op == token.AND {
				if id, ok := ast.Unparen(x.X).(*ast.Ident); ok && info.Uses[id] != nil {
					assigned[info.Uses[id]] = append(assigned[info.Uses[id]], nil)
				}
			}
		}
		return true
	})
	unknown := []part{{Kind: "?"}}
	var partsOf func(e ast.Expr, depth int) []part
	local := func(obj types.Object, depth int) []part {
		steps := assigned[obj]
		if len(steps) == 0 || depth > 6 {
			return unknown
		}
		var found []part
		for i, step := range steps {
			a, ok := step.(*ast.AssignStmt)
			if !ok {
				return unknown
			}
			if len(a.Rhs) == 0 {
				continue // var x T: empty
			}
			rhs := ast.Unparen(a.Rhs[0])
			if i == 0 && a.Tok != token.ADD_ASSIGN {
				found = partsOf(rhs, depth+1)
				continue
			}
			switch a.Tok {
			case token.ADD_ASSIGN:
				found = append(found, partsOf(rhs, depth+1)...)
				continue
			case token.ASSIGN:
				// x = append(x, items...) adds to x.
				if call, ok := rhs.(*ast.CallExpr); ok && len(call.Args) > 0 {
					if b, ok := info.Uses[identOf(call.Fun)].(*types.Builtin); ok && b.Name() == "append" {
						if id, ok := ast.Unparen(call.Args[0]).(*ast.Ident); ok && info.Uses[id] == obj {
							found = append(found, appended(call, partsOf, depth+1)...)
							continue
						}
					}
				}
			}
			return unknown
		}
		return found
	}
	partsOf = func(e ast.Expr, depth int) []part {
		e = ast.Unparen(e)
		if depth > 8 {
			return unknown
		}
		if tv, ok := info.Types[e]; ok && tv.Value != nil && tv.Value.Kind() == constant.String {
			return []part{{Kind: "s", Value: constant.StringVal(tv.Value)}}
		}
		switch x := e.(type) {
		case *ast.Ident:
			obj := info.Uses[x]
			if i, ok := index[obj]; ok {
				return []part{{Kind: "p", Index: i}}
			}
			if f, ok := obj.(*types.Func); ok {
				if ref := functionRef(f); ref != "" {
					return []part{{Kind: "fn", Value: ref}}
				}
				return unknown
			}
			if v, ok := obj.(*types.Var); ok && !v.IsField() && v.Parent() != nil && v.Parent() != v.Pkg().Scope() {
				return local(obj, depth)
			}
		case *ast.BinaryExpr:
			if x.Op == token.ADD {
				return append(partsOf(x.X, depth+1), partsOf(x.Y, depth+1)...)
			}
		case *ast.SelectorExpr:
			if sel := info.Selections[x]; sel != nil && sel.Kind() == types.FieldVal {
				if ref := objectRef(sel.Obj()); ref != "" {
					return []part{{Kind: "f", Value: ref}}
				}
			}
			if ref := function(x); ref != "" {
				return []part{{Kind: "fn", Value: ref}}
			}
		case *ast.CallExpr:
			if b, ok := info.Uses[identOf(x.Fun)].(*types.Builtin); ok {
				switch b.Name() {
				case "append":
					if len(x.Args) == 0 {
						return unknown
					}
					return append(partsOf(x.Args[0], depth+1), appended(x, partsOf, depth+1)...)
				case "make":
					return nil
				}
				return unknown
			}
			// The standard library's path.Join joins its arguments with
			// slashes (the reader collapses doubled ones).
			if f, ok := info.Uses[identOf(x.Fun)].(*types.Func); ok && f.Pkg() != nil && f.Pkg().Path() == "path" && f.Name() == "Join" && !x.Ellipsis.IsValid() {
				var found []part
				for i, arg := range x.Args {
					if i > 0 {
						found = append(found, part{Kind: "s", Value: "/"})
					}
					found = append(found, partsOf(arg, depth+1)...)
				}
				return found
			}
			if ref := function(x); ref != "" {
				return []part{{Kind: "fn", Value: ref}}
			}
		case *ast.CompositeLit:
			if _, ok := info.TypeOf(x).Underlying().(*types.Slice); ok {
				var found []part
				for _, element := range x.Elts {
					found = append(found, partsOf(element, depth+1)...)
				}
				return found
			}
		}
		return unknown
	}
	out := fact{Kind: "record", Callee: functionRef(fn)}
	if out.Callee == "" {
		return
	}
	scopedFields(fd, sig, info, index, objectRef, partsOf, out.Callee, emit)
	fieldReads(fd, info, objectRef, functionRef, out.Callee, emit)
	ast.Inspect(fd.Body, func(n ast.Node) bool {
		literal, ok := n.(*ast.CompositeLit)
		if !ok {
			return true
		}
		t := info.TypeOf(literal)
		if t == nil {
			return true
		}
		named, ok := types.Unalias(t).(*types.Named)
		if !ok || named.Obj().Pkg() == nil {
			return true
		}
		if f, _, _ := where(named.Obj().Pos()); f == "" {
			return true
		}
		st, ok := named.Underlying().(*types.Struct)
		if !ok || !recordShaped(st) {
			return true
		}
		record := fact{Kind: "record", Callee: out.Callee}
		record.File, record.Line, record.Column = where(literal.Pos())
		for i, element := range literal.Elts {
			// Keyed (Route{Path: p}) or positional (Route{"GET", p, h}).
			var field *types.Var
			value := element
			if kv, ok := element.(*ast.KeyValueExpr); ok {
				key, ok := kv.Key.(*ast.Ident)
				if !ok {
					continue
				}
				field, _ = info.Uses[key].(*types.Var)
				value = kv.Value
			} else if i < st.NumFields() {
				field = st.Field(i)
			}
			if field == nil || !field.IsField() || paramKind(field.Type()) == "" {
				continue
			}
			if ref := objectRef(field); ref != "" {
				record.Record = append(record.Record, recordField{ref, partsOf(value, 0)})
			}
		}
		if len(record.Record) > 0 {
			emit(record)
		}
		return true
	})
}

// interfaceFills emits a "fill" fact for each struct literal, in a module
// function, that sets an interface-typed field of a module struct to one of
// the function's interface-typed parameters (APIResponse{Data: data} in
// func NewSuccessResponse(message string, data any) APIResponse), or to a
// value whose static type is a named type (PageResult{List: users}): each
// argument pairs the field's reference with the parameter's, or carries
// the value's type. What a caller passes that parameter, or that type, is
// then what the field holds.
func interfaceFills(fd *ast.FuncDecl, fn *types.Func, info *types.Info, objectRef func(types.Object) string, functionRef func(*types.Func) string, where func(token.Pos) (string, int, int), named func(types.Type) *namedType, emit func(fact)) {
	callee := functionRef(fn)
	if callee == "" {
		return
	}
	sig := fn.Type().(*types.Signature)
	params := map[types.Object]bool{}
	for i := 0; i < sig.Params().Len(); i++ {
		if types.IsInterface(sig.Params().At(i).Type()) {
			params[sig.Params().At(i)] = true
		}
	}
	ast.Inspect(fd.Body, func(n ast.Node) bool {
		literal, ok := n.(*ast.CompositeLit)
		if !ok {
			return true
		}
		t := info.TypeOf(literal)
		if t == nil {
			return true
		}
		holder, ok := types.Unalias(t).(*types.Named)
		if !ok || holder.Obj().Pkg() == nil {
			return true
		}
		if f, _, _ := where(holder.Obj().Pos()); f == "" {
			return true
		}
		st, ok := holder.Underlying().(*types.Struct)
		if !ok {
			return true
		}
		out := fact{Kind: "fill", Callee: callee}
		for i, element := range literal.Elts {
			// Keyed (Response{Data: data}) or positional (Response{code,
			// data, msg}).
			var field *types.Var
			expr := element
			if kv, ok := element.(*ast.KeyValueExpr); ok {
				key, ok := kv.Key.(*ast.Ident)
				if !ok {
					continue
				}
				field, _ = info.Uses[key].(*types.Var)
				expr = kv.Value
			} else if i < st.NumFields() {
				field = st.Field(i)
			}
			if field == nil || !field.IsField() || !types.IsInterface(field.Type()) {
				continue
			}
			from := objectRef(field)
			if from == "" {
				continue
			}
			if value, ok := ast.Unparen(expr).(*ast.Ident); ok && params[info.Uses[value]] {
				if to := objectRef(info.Uses[value]); to != "" {
					out.Arguments = append(out.Arguments, argument{Ref: from, Parameter: to})
				}
				continue
			}
			// A value of a named type (through pointers, slices and
			// arrays): the field holds that type.
			if vt := info.TypeOf(expr); vt != nil && !types.IsInterface(vt) {
				if n := named(vt); n != nil && n.File != "" {
					out.Arguments = append(out.Arguments, argument{Ref: from, Type: n})
				}
			}
		}
		if len(out.Arguments) > 0 {
			out.File, out.Line, out.Column = where(literal.Pos())
			emit(out)
		}
		return true
	})
}

// appended is the parts of the items an append call adds (its arguments
// after the first), a spread parameter marked as such.
func appended(call *ast.CallExpr, partsOf func(ast.Expr, int) []part, depth int) []part {
	var found []part
	for i, arg := range call.Args[1:] {
		got := partsOf(arg, depth)
		if call.Ellipsis.IsValid() && i == len(call.Args)-2 {
			for j := range got {
				got[j].Spread = true
			}
		}
		found = append(found, got...)
	}
	return found
}

// holdsLibraryValue says whether a function takes a value of a library's
// named type and returns one of the module's struct types, which may hold
// it (a constructor of a wrapper around a router, see builtFields).
func holdsLibraryValue(sig *types.Signature, where func(token.Pos) (string, int, int)) bool {
	module := func(t types.Type) (bool, bool) {
		if p, ok := t.(*types.Pointer); ok {
			t = p.Elem()
		}
		named, ok := types.Unalias(t).(*types.Named)
		if !ok || named.Obj().Pkg() == nil {
			return false, false
		}
		f, _, _ := where(named.Obj().Pos())
		_, isStruct := named.Underlying().(*types.Struct)
		return f != "", isStruct
	}
	if sig.Results().Len() == 0 {
		return false
	}
	if own, isStruct := module(sig.Results().At(0).Type()); !own || !isStruct {
		return false
	}
	for i := 0; i < sig.Params().Len(); i++ {
		if own, _ := module(sig.Params().At(i).Type()); !own {
			if t := sig.Params().At(i).Type(); t != nil {
				if _, ok := types.Unalias(t).(*types.Basic); ok {
					continue
				}
				if p, ok := t.(*types.Pointer); ok {
					t = p.Elem()
				}
				if _, ok := types.Unalias(t).(*types.Named); ok {
					return true
				}
			}
		}
	}
	return false
}

// routeShaped says whether a function's parameters can register a route:
// a string (or []string) parameter, for the path, and a parameter of a
// func or interface type, or a slice or map of them, for the handlers. The
// shape, not the name, picks the functions whose forwarding of their
// parameters to a router is followed.
func routeShaped(sig *types.Signature) bool {
	text, handler := false, false
	for i := 0; i < sig.Params().Len(); i++ {
		t := sig.Params().At(i).Type()
		if s, ok := t.Underlying().(*types.Slice); ok {
			t = s.Elem()
		} else if m, ok := t.Underlying().(*types.Map); ok {
			t = m.Elem()
		}
		switch u := t.Underlying().(type) {
		case *types.Basic:
			if u.Kind() == types.String {
				text = true
			}
		case *types.Signature, *types.Interface:
			handler = true
		}
	}
	return text && handler
}

type argument struct {
	Texts   []string     `json:"texts,omitempty"`
	Strings [][]string   `json:"strings,omitempty"`
	Result  *resultField `json:"result,omitempty"`
	Type    *namedType   `json:"type,omitempty"`
	// The argument's static type is an interface: what it holds at run
	// time is not known.
	Interface bool `json:"interface,omitempty"`
	// A map literal keyed by constant strings (gin.H{"data": item},
	// map[string]any{...}): each entry's key and the named type of its
	// value, as an encoder writes them.
	Entries []mapEntry `json:"entries,omitempty"`
	// "o:file:line:column" of the variable or field the argument names, or
	// "c:file:line:column" of the call it is (see reference).
	Ref string `json:"ref,omitempty"`
	// "f:file:line:column" of the module's function or method the argument
	// names, or that a call argument calls (a handler factory).
	Function string `json:"function,omitempty"`
	// "f:file:line:column" of the one module function or method a call
	// argument is given as a value (auth(handler, false)): what such a
	// wrapper runs around.
	Wrapped string `json:"wrapped,omitempty"`
	// The reference of the first parameter of a func literal argument.
	Literal string `json:"literal,omitempty"`
	// The reference of the first parameter of the module's function or
	// method an argument names as a value (r.Route("/x", api.Routes)).
	Callback string `json:"callback,omitempty"`
	// On a "pass" fact: the reference of the callee's parameter it fills.
	Parameter string `json:"parameter,omitempty"`
	// The type parameter the argument's static type is (through pointers,
	// slices and arrays), by name: var m T; db.First(&m).
	TypeParameter string `json:"type_parameter,omitempty"`
	// A chain of struct fields (cfg.Redis.Address): their keys in the
	// configuration file the struct is read from ("redis.address"), by
	// json (else yaml) tag or name, lowercased.
	Field string `json:"field,omitempty"`
	// A chain of struct fields through a type the repository decodes its
	// configuration into (configTypes): the key path of the value in the
	// configuration document, from its root, as the decoder keys fields
	// ("kafkatopics.productcreate.topicname"), lowercased.
	Config string `json:"config,omitempty"`
	// An environment lookup (os.Getenv("REDIS_ADDR")): the variable's name.
	Env string `json:"env,omitempty"`
	// With Env: the text the code uses when the variable is unset or
	// empty (environmentDefaults), when it gives one.
	Default *string `json:"default,omitempty"`
	// A concatenation whose one operand not fixed is a configuration or
	// environment read ("/" + cfg.Prefix + "/v1"): that operand's Config,
	// Env and Default. Texts holds the concatenation with Placeholder for
	// it.
	Part *argument `json:"part,omitempty"`
}

// fieldPath is the configuration key path of a chain of at least two
// struct fields (cfg.Redis.Address: "redis.address"), from the outermost
// field read; "" when the expression is not one.
// configReads emits a "config_read" fact for each longest chain of struct
// fields (cfg.Redis.Address) that fieldPath keys, when a json or yaml tag
// names at least one of its fields and the chain reads through a type the
// repository decodes from a file's contents (decodedTypes).
func configReads(file *ast.File, info *types.Info, emit func(fact), where func(token.Pos) (string, int, int), helpers map[string]environmentHelper, written map[string]fieldValue) {
	// A "config_value" fact for each chain of struct fields through a
	// configType, with the value's key path from the document's root; a
	// "constant_value" fact for each name (x, pkg.X) of a string constant
	// that a call or composite literal is given, with its value.
	constantName := func(expr ast.Expr) {
		switch ast.Unparen(expr).(type) {
		case *ast.Ident, *ast.SelectorExpr:
		default:
			return
		}
		tv, ok := info.Types[expr]
		if !ok || tv.Value == nil || tv.Value.Kind() != constant.String {
			return
		}
		out := fact{Kind: "constant_value", Value: constant.StringVal(tv.Value)}
		out.File, out.Line, out.Column = where(expr.Pos())
		emit(out)
	}
	// An "env_value" fact for each expression that reads an environment
	// variable through a field an env library sets (envName), a field the
	// module writes once from one (writtenFields), or a call of an
	// environment helper returning its value (helperValue): its name, and
	// the text used when it is unset.
	ref := func(obj types.Object) string {
		f, line, column := where(obj.Pos())
		return fmt.Sprintf("o:%s:%d:%d", f, line, column)
	}
	environment := func(expr ast.Expr, name string, fallback *string) {
		out := fact{Kind: "env_value", Key: name, Default: fallback}
		if _, ok := expr.(*ast.CallExpr); ok {
			// A call and the selector naming it start at one place.
			out.Path = "call"
		}
		out.File, out.Line, out.Column = where(expr.Pos())
		emit(out)
	}
	ast.Inspect(file, func(node ast.Node) bool {
		switch n := node.(type) {
		case *ast.SelectorExpr:
			if path := configPath(n, info); path != "" {
				out := fact{Kind: "config_value", Path: path}
				out.File, out.Line, out.Column = where(n.Pos())
				emit(out)
			} else if name, fallback := envName(n, info); name != "" {
				environment(n, name, fallback)
			} else if s := info.Selections[n]; s != nil && s.Kind() == types.FieldVal {
				if v, ok := written[ref(s.Obj())]; ok {
					if v.function != "" {
						// Read as the constructor's parameter, folded
						// through the constructor's callers.
						out := fact{Kind: "field_param", Callee: v.function, Value: strconv.Itoa(v.index)}
						out.File, out.Line, out.Column = where(n.Pos())
						emit(out)
					} else if v.env != "" {
						environment(n, v.env, v.fallback)
					} else if v.text != nil {
						out := fact{Kind: "constant_value", Value: *v.text}
						out.File, out.Line, out.Column = where(n.Pos())
						emit(out)
					} else if v.items != nil {
						out := fact{Kind: "constant_items", Items: v.items}
						out.File, out.Line, out.Column = where(n.Pos())
						emit(out)
					} else if v.config != "" {
						// Read as the configuration value its one write
						// gives it.
						out := fact{Kind: "config_value", Path: v.config}
						out.File, out.Line, out.Column = where(n.Pos())
						emit(out)
					}
				}
			}
		case *ast.CallExpr:
			if fn := calleeFunc(n, info); fn != nil && fn.Pkg() != nil {
				f, line, column := where(fn.Pos())
				if v, ok := helperValue(info, n, helpers, fmt.Sprintf("f:%s:%d:%d", f, line, column)); ok {
					environment(n, v.env, v.fallback)
				}
			}
			if fn := returningAccessor(n, info); fn != nil {
				// The accessor's one return, read in its own file
				// (returned): what the call gives.
				if f, line, column := where(fn.Pos()); f != "" {
					out := fact{Kind: "method_return", Callee: fmt.Sprintf("f:%s:%d:%d", f, line, column)}
					out.File, out.Line, out.Column = where(n.Pos())
					emit(out)
				}
			}
			for _, arg := range n.Args {
				constantName(arg)
			}
		case *ast.CompositeLit:
			for _, e := range n.Elts {
				if kv, ok := e.(*ast.KeyValueExpr); ok {
					constantName(kv.Value)
				} else {
					constantName(e)
				}
			}
		}
		return true
	})
	inner := map[ast.Expr]bool{}
	ast.Inspect(file, func(node ast.Node) bool {
		sel, ok := node.(*ast.SelectorExpr)
		if !ok || inner[sel] {
			return true
		}
		for e := ast.Unparen(sel.X); ; {
			s, ok := e.(*ast.SelectorExpr)
			if !ok {
				break
			}
			inner[s] = true
			e = ast.Unparen(s.X)
		}
		path := strings.Join(fieldKeys(sel, info), ".")
		if path == "" || !taggedChain(sel, info) || !configChain(sel, info) {
			// A shorter chain may still be keyed (cfg.Redis.Address.String).
			if x, ok := ast.Unparen(sel.X).(*ast.SelectorExpr); ok {
				inner[x] = false
			}
			return true
		}
		out := fact{Kind: "config_read", Path: path}
		out.File, out.Line, out.Column = where(sel.Pos())
		emit(out)
		return true
	})
}

// decodedConfig holds the typeKey of each type decodedTypes finds.
var decodedConfig = map[string]bool{}

// configChain reports whether a struct type the chain of fields expr reads
// through is one the repository decodes from a file's contents.
func configChain(expr ast.Expr, info *types.Info) bool {
	e := ast.Unparen(expr)
	for {
		sel, ok := e.(*ast.SelectorExpr)
		if !ok {
			return false
		}
		s := info.Selections[sel]
		if s == nil || s.Kind() != types.FieldVal {
			return false
		}
		if decodedConfig[typeKey(s.Recv())] {
			return true
		}
		e = ast.Unparen(sel.X)
	}
}

// typeKey names a named type (through one pointer) by package path and
// name; "" for any other type.
func typeKey(t types.Type) string {
	if p, ok := t.(*types.Pointer); ok {
		t = p.Elem()
	}
	n, ok := t.(*types.Named)
	if !ok || n.Obj().Pkg() == nil {
		return ""
	}
	return n.Obj().Pkg().Path() + "." + n.Obj().Name()
}

// fileReaders are the standard library calls that read a file's contents.
var fileReaders = map[string]bool{
	"os.ReadFile": true, "os.Open": true, "os.OpenFile": true,
	"io/ioutil.ReadFile": true,
}

// decoderPackages decode structured text (JSON, YAML, TOML, XML) into a
// value whose address they are given, and the struct tag each keys fields
// by.
var decoderPackages = map[string]string{
	"encoding/json": "json", "encoding/xml": "xml",
	"gopkg.in/yaml.v2": "yaml", "gopkg.in/yaml.v3": "yaml",
	"sigs.k8s.io/yaml": "json", "github.com/ghodss/yaml": "json",
	"github.com/BurntSushi/toml": "toml", "github.com/pelletier/go-toml": "toml",
	"github.com/pelletier/go-toml/v2": "toml",
}

func calleeFunc(call *ast.CallExpr, info *types.Info) *types.Func {
	var id *ast.Ident
	switch f := ast.Unparen(call.Fun).(type) {
	case *ast.Ident:
		id = f
	case *ast.SelectorExpr:
		id = f.Sel
	default:
		return nil
	}
	fn, _ := info.Uses[id].(*types.Func)
	return fn
}

// decoding is how a library call fills the value it is given the address
// of (or whose type it is given as a type argument): from the environment
// variables its fields' tags name (env, as flavor names them), else from
// structured text keyed by tag, under prefix. known is false when the
// prefix is not a constant; prefixParam is the parameter of a wrapper the
// prefix is passed in (-1: none), so a caller's constant there is it.
type decoding struct {
	env         bool
	flavor      string
	tag         string
	prefix      string
	known       bool
	prefixParam int
}

// apply records t as decoded as d says: an envType, or a configType that
// is held (decodedConfig) as read from a file's contents.
func (d decoding) apply(t types.Type, into map[string]types.Type) {
	if d.env {
		if d.known {
			envRoot(t, d.flavor, d.prefix)
		}
		return
	}
	holdTypes(t, into)
	if d.known {
		configRoot(t, d.tag, strings.ToLower(d.prefix))
	}
}

// decodeWrapper is a function or method of the module that hands a value
// it is given on to a decoding: through its parameter param (any,
// interface{}: func Load(path string, cfg any) error { ...;
// viper.Unmarshal(cfg) }), or as its type parameter typeParam (func
// Load[T any]() (*T, error) { var c T; ...; json.Unmarshal(data, &c) }), the
// other -1; or a value of the type fixed whose prefix it is passed
// (how.prefixParam).
type decodeWrapper struct {
	param     int
	typeParam int
	fixed     types.Type
	how       decoding
}

// decodeWrappers holds the decodeWrappers of each function by its
// reference (key in main).
var decodeWrappers = map[string]map[decodeWrapper]bool{}

// wrapperMethods holds, by method name, the receiver type of each method
// that is a decodeWrapper, by its reference: a call of an interface's
// method of that name calls it when the type implements the interface.
var wrapperMethods = map[string]map[string]types.Type{}

// calleeIdent is the identifier naming the function a call calls, through
// an explicit instantiation (env.ParseAs[Config]()).
func calleeIdent(call *ast.CallExpr) *ast.Ident {
	fun := ast.Unparen(call.Fun)
	switch f := fun.(type) {
	case *ast.IndexExpr:
		fun = ast.Unparen(f.X)
	case *ast.IndexListExpr:
		fun = ast.Unparen(f.X)
	}
	switch f := fun.(type) {
	case *ast.Ident:
		return f
	case *ast.SelectorExpr:
		return f.Sel
	}
	return nil
}

// decodedTypes are the named types the repository decodes from a file's
// contents, and every named type their fields hold, and the struct types
// env libraries set from environment variables (envTypes): inside one
// function, a value read by os.ReadFile or os.Open (or built from such a
// value) reaches a decoder of a structured-text package with the address
// of a variable of that type, or a configuration or env library call
// (configLoaders, envLoaders) is given its address or names it as its type
// argument. A function handing its own parameter (or type parameter) on to
// one is a decodeWrapper, and the type is then the one each call of it
// (go/types: a static call, or a method called on a known type) passes;
// it reports whether it found a decodeWrapper not known before, so the
// caller repeats it until none is new (a wrapper of a wrapper).
func decodedTypes(files []*ast.File, info *types.Info, into map[string]types.Type, ref func(*types.Func) string) bool {
	found := false
	for _, file := range files {
		ast.Inspect(file, func(node ast.Node) bool {
			var body *ast.BlockStmt
			// The function declaration around the body: a decoding of one
			// of its parameters makes it a wrapper.
			var signature *types.Signature
			self := ""
			var method string
			switch fn := node.(type) {
			case *ast.FuncDecl:
				body = fn.Body
				if f, ok := info.Defs[fn.Name].(*types.Func); ok {
					signature, _ = f.Type().(*types.Signature)
					self = ref(f)
					method = f.Name()
				}
			case *ast.FuncLit:
				body = fn.Body
			}
			if body == nil {
				return true
			}
			wrap := func(w decodeWrapper) {
				if self == "" {
					return
				}
				if decodeWrappers[self] == nil {
					decodeWrappers[self] = map[decodeWrapper]bool{}
				}
				if !decodeWrappers[self][w] {
					decodeWrappers[self][w] = true
					found = true
				}
				if signature != nil && signature.Recv() != nil {
					if wrapperMethods[method] == nil {
						wrapperMethods[method] = map[string]types.Type{}
					}
					wrapperMethods[method][self] = signature.Recv().Type()
				}
			}
			// The index of the parameter of the declaration around the body
			// expr names, else -1.
			parameter := func(expr ast.Expr) int {
				id, ok := ast.Unparen(expr).(*ast.Ident)
				if !ok || signature == nil {
					return -1
				}
				v, ok := info.Uses[id].(*types.Var)
				if !ok {
					return -1
				}
				for i := 0; i < signature.Params().Len(); i++ {
					if signature.Params().At(i) == v {
						return i
					}
				}
				return -1
			}
			typeParameter := func(t types.Type) int {
				tp, ok := types.Unalias(t).(*types.TypeParam)
				if !ok || signature == nil {
					return -1
				}
				for i := 0; i < signature.TypeParams().Len(); i++ {
					if signature.TypeParams().At(i) == tp {
						return i
					}
				}
				return -1
			}
			// The prefix an argument gives: a constant, or the declaration's
			// parameter it is passed in.
			prefix := func(how decoding, arg ast.Expr) decoding {
				how.prefix, how.known, how.prefixParam = "", false, -1
				if tv, ok := info.Types[arg]; ok && tv.Value != nil && tv.Value.Kind() == constant.String {
					how.prefix, how.known = constant.StringVal(tv.Value), true
				} else if i := parameter(arg); i >= 0 {
					how.prefixParam = i
				}
				return how
			}
			// A type the decoding fills: recorded, or, a type parameter of
			// the declaration, a wrapper of it.
			typed := func(t types.Type, how decoding) {
				if i := typeParameter(t); i >= 0 {
					wrap(decodeWrapper{-1, i, nil, how})
					return
				}
				if types.IsInterface(t) {
					return
				}
				if how.prefixParam >= 0 {
					// Read under the prefix each caller passes; read from
					// the file whatever it is.
					wrap(decodeWrapper{-1, -1, t, how})
					how.known, how.prefixParam = false, -1
				}
				how.apply(t, into)
			}
			// The value the decoding is given the address of: its type, or,
			// held in a parameter of the declaration whose static type is
			// an interface (cfg any, or &cfg of one), a wrapper of it.
			target := func(arg ast.Expr, how decoding) {
				t := info.TypeOf(arg)
				if t == nil {
					return
				}
				if p, ok := t.Underlying().(*types.Pointer); ok {
					// (A type parameter counts as an interface.)
					if typeParameter(p.Elem()) >= 0 || !types.IsInterface(p.Elem()) {
						typed(p.Elem(), how)
						return
					}
					u, ok := ast.Unparen(arg).(*ast.UnaryExpr)
					if !ok || u.Op != token.AND {
						return
					}
					arg = u.X
				} else if !types.IsInterface(t) {
					return
				}
				if i := parameter(arg); i >= 0 && types.IsInterface(info.TypeOf(arg)) {
					wrap(decodeWrapper{i, -1, nil, how})
				}
			}
			tainted := map[types.Object]bool{}
			taints := func(expr ast.Expr) bool {
				found := false
				ast.Inspect(expr, func(n ast.Node) bool {
					switch x := n.(type) {
					case *ast.Ident:
						if o := info.Uses[x]; o != nil && tainted[o] {
							found = true
						}
					case *ast.CallExpr:
						if fn := calleeFunc(x, info); fn != nil && fn.Pkg() != nil &&
							fileReaders[fn.Pkg().Path()+"."+fn.Name()] {
							found = true
						}
					}
					return !found
				})
				return found
			}
			mark := func(lhs []ast.Expr, rhs []ast.Expr) bool {
				changed := false
				for i, l := range lhs {
					r := rhs[0]
					if len(rhs) == len(lhs) {
						r = rhs[i]
					}
					id, ok := ast.Unparen(l).(*ast.Ident)
					if !ok || !taints(r) {
						continue
					}
					o := info.Defs[id]
					if o == nil {
						o = info.Uses[id]
					}
					if o != nil && !tainted[o] {
						tainted[o] = true
						changed = true
					}
				}
				return changed
			}
			for changed := true; changed; {
				changed = false
				ast.Inspect(body, func(n ast.Node) bool {
					switch s := n.(type) {
					case *ast.AssignStmt:
						changed = mark(s.Lhs, s.Rhs) || changed
					case *ast.ValueSpec:
						if len(s.Values) > 0 {
							lhs := make([]ast.Expr, len(s.Names))
							for i, name := range s.Names {
								lhs[i] = name
							}
							changed = mark(lhs, s.Values) || changed
						}
					}
					return true
				})
			}
			ast.Inspect(body, func(n ast.Node) bool {
				call, ok := n.(*ast.CallExpr)
				if !ok {
					return true
				}
				id := calleeIdent(call)
				if id == nil {
					return true
				}
				fn, _ := info.Uses[id].(*types.Func)
				if fn == nil || fn.Pkg() == nil {
					return true
				}
				// The type arguments of a generic function's call
				// (env.ParseAs[Config](), Load[Config]("app.yaml")).
				var typeArgs *types.TypeList
				if inst, ok := info.Instances[id]; ok {
					typeArgs = inst.TypeArgs
				}
				// A call of a decodeWrapper: the value its caller passes. A
				// call of an interface's method calls each wrapper method of
				// that name whose type implements the interface.
				called := []string{ref(fn)}
				if sig, ok := fn.Type().(*types.Signature); ok && sig.Recv() != nil {
					if iface, ok := sig.Recv().Type().Underlying().(*types.Interface); ok {
						for k, recv := range wrapperMethods[fn.Name()] {
							if types.Implements(recv, iface) {
								called = append(called, k)
							}
						}
						sort.Strings(called[1:])
					}
				}
				var wrappers []decodeWrapper
				for _, k := range called {
					for w := range decodeWrappers[k] {
						wrappers = append(wrappers, w)
					}
				}
				for _, w := range wrappers {
					how := w.how
					if how.prefixParam >= 0 {
						if how.prefixParam >= len(call.Args) {
							continue
						}
						how = prefix(how, call.Args[how.prefixParam])
					}
					if w.param >= 0 && w.param < len(call.Args) {
						target(call.Args[w.param], how)
					}
					if w.typeParam >= 0 && typeArgs != nil && w.typeParam < typeArgs.Len() {
						typed(typeArgs.At(w.typeParam), how)
					}
					if w.fixed != nil {
						typed(w.fixed, how)
					}
				}
				// A library call filling every value whose address it is
				// given, or the type it is given as its type argument.
				fill := func(how decoding) {
					for _, arg := range call.Args {
						target(arg, how)
					}
					if typeArgs != nil {
						for i := 0; i < typeArgs.Len(); i++ {
							typed(typeArgs.At(i), how)
						}
					}
				}
				if loader, ok := moduleModel(envLoaders, fn.Pkg().Path(), "."+fn.Name()); ok {
					// The library sets fields from environment variables
					// their tags name (cleanenv also reads a file: below).
					how := decoding{env: true, flavor: loader.flavor, known: true, prefixParam: -1}
					if loader.prefix >= 0 {
						if loader.prefix >= len(call.Args) {
							return true
						}
						how = prefix(how, call.Args[loader.prefix])
					}
					if loader.options >= 0 {
						// The options a caarlos0/env call is given: their
						// Prefix, when a literal shows it.
						how.known = false
						if loader.options < len(call.Args) {
							if lit, ok := ast.Unparen(call.Args[loader.options]).(*ast.CompositeLit); ok {
								how.known = true
								for _, e := range lit.Elts {
									kv, ok := e.(*ast.KeyValueExpr)
									if !ok {
										how.known = false
										break
									}
									if key, ok := kv.Key.(*ast.Ident); ok && key.Name == "Prefix" {
										how = prefix(how, kv.Value)
										if how.prefixParam >= 0 {
											// Not followed into callers.
											how.known, how.prefixParam = false, -1
										}
									}
								}
							}
						}
					}
					fill(how)
				}
				if loader, ok := moduleModel(configLoaders, fn.Pkg().Path(), "."+fn.Name()); ok {
					// The library reads the configuration files itself.
					how := decoding{tag: loader.tag, known: true, prefixParam: -1}
					if loader.prefix >= 0 {
						if loader.prefix >= len(call.Args) {
							return true
						}
						how = prefix(how, call.Args[loader.prefix])
					}
					if loader.options >= 0 && loader.options < len(call.Args) {
						tag, ok := optionsTag(call.Args[loader.options:], loader.tag, info, fn.Pkg())
						how.tag = tag
						if !ok {
							// Read from a file, under keys not known.
							how.known, how.prefixParam = false, -1
						}
					}
					fill(how)
					return true
				}
				tag, ok := moduleModel(decoderPackages, fn.Pkg().Path(), "")
				if !ok {
					return true
				}
				from := false
				if sel, ok := ast.Unparen(call.Fun).(*ast.SelectorExpr); ok && taints(sel.X) {
					from = true
				}
				for _, arg := range call.Args {
					from = from || taints(arg)
				}
				if !from {
					return true
				}
				fill(decoding{tag: tag, known: true, prefixParam: -1})
				return true
			})
			return true
		})
	}
	return found
}

// configLoader is a library call that reads configuration files itself and
// decodes them into the value whose address it is given: the struct tag
// it keys fields by ("" when it follows the file's format: json, yaml or
// toml), the argument holding the key the value is read from (-1 when
// it reads the whole document), and the first of the decoder options it
// takes (viper's DecoderConfigOption, which may set the tag; -1: none).
type configLoader struct {
	tag     string
	prefix  int
	options int
}

var configLoaders = map[string]configLoader{
	"github.com/spf13/viper.Unmarshal":                {"mapstructure", -1, 1},
	"github.com/spf13/viper.UnmarshalExact":           {"mapstructure", -1, 1},
	"github.com/spf13/viper.UnmarshalKey":             {"mapstructure", 0, 2},
	"github.com/knadh/koanf.Unmarshal":                {"koanf", 0, -1},
	"github.com/knadh/koanf/v2.Unmarshal":             {"koanf", 0, -1},
	"github.com/ilyakaznacheev/cleanenv.ReadConfig":   {"", -1, -1},
	"github.com/zeromicro/go-zero/core/conf.MustLoad": {"json", -1, -1},
	"github.com/zeromicro/go-zero/core/conf.Load":     {"json", -1, -1},
}

// optionsTag is the struct tag a decoder keys fields by when given the
// options args: tag, or the constant a func literal among them sets its
// config's TagName to (func(c *mapstructure.DecoderConfig) { c.TagName =
// "env" }); ok is false when an option may set it otherwise (a
// function value or a call of the module's).
func optionsTag(args []ast.Expr, tag string, info *types.Info, library *types.Package) (string, bool) {
	for _, arg := range args {
		switch a := ast.Unparen(arg).(type) {
		case *ast.CallExpr:
			// The library's own option constructors (viper.DecodeHook).
			if fn := calleeFunc(a, info); fn == nil || fn.Pkg() != library {
				return "", false
			}
		case *ast.FuncLit:
			ok := true
			ast.Inspect(a.Body, func(n ast.Node) bool {
				assign, isAssign := n.(*ast.AssignStmt)
				if !isAssign {
					return true
				}
				for i, l := range assign.Lhs {
					sel, isSel := ast.Unparen(l).(*ast.SelectorExpr)
					if !isSel || sel.Sel.Name != "TagName" {
						continue
					}
					if len(assign.Rhs) != len(assign.Lhs) {
						ok = false
						continue
					}
					tv, known := info.Types[assign.Rhs[i]]
					if !known || tv.Value == nil || tv.Value.Kind() != constant.String {
						ok = false
						continue
					}
					tag = constant.StringVal(tv.Value)
				}
				return true
			})
			if !ok {
				return "", false
			}
		default:
			return "", false
		}
	}
	return tag, true
}

// majorSuffix matches the major version Go's semantic import versioning
// puts at the end of a module path: /v2 and above, or gopkg.in's .v1 and
// above.
var majorSuffix = regexp.MustCompile(`^(.+?)(/v|\.v)([0-9]+)$`)

// moduleFamily is a package path without its major version, and that
// version (1 when the path names none).
func moduleFamily(path string) (string, string, int) {
	if m := majorSuffix.FindStringSubmatch(path); m != nil {
		if n, err := strconv.Atoi(m[3]); err == nil && (m[2] == ".v" || n >= 2) {
			return m[1], m[2], n
		}
	}
	return path, "", 1
}

// moduleModel looks a library model up by package path and the rest of
// its key: the path's own entry, else the entry of the same module's
// nearest major version the table names (the highest not above it, else
// the lowest). A later major of a module is the same library; tables are
// written for the majors their authors knew.
func moduleModel[T any](table map[string]T, path, rest string) (T, bool) {
	if found, ok := table[path+rest]; ok {
		return found, true
	}
	base, _, major := moduleFamily(path)
	var best, lowest T
	bestMajor, lowestMajor := 0, 0
	for key, model := range table {
		if !strings.HasSuffix(key, rest) {
			continue
		}
		b, _, m := moduleFamily(strings.TrimSuffix(key, rest))
		if b != base {
			continue
		}
		if m <= major && m > bestMajor {
			best, bestMajor = model, m
		}
		if lowestMajor == 0 || m < lowestMajor {
			lowest, lowestMajor = model, m
		}
	}
	if bestMajor > 0 {
		return best, true
	}
	return lowest, lowestMajor > 0
}

// envLoader is a library call that sets the fields of the value whose
// address it is given (or whose type it is given as a type argument:
// env.ParseAs[Config]()) from environment variables their struct tags
// name: how it names them (flavor), the argument holding a prefix of every
// name (-1 for none), and the argument holding options whose Prefix field
// is one (-1 for none).
type envLoader struct {
	flavor  string
	prefix  int
	options int
}

var envLoaders = map[string]envLoader{
	"github.com/ilyakaznacheev/cleanenv.ReadConfig":    {"cleanenv", -1, -1},
	"github.com/ilyakaznacheev/cleanenv.ReadEnv":       {"cleanenv", -1, -1},
	"github.com/kelseyhightower/envconfig.Process":     {"envconfig", 0, -1},
	"github.com/kelseyhightower/envconfig.MustProcess": {"envconfig", 0, -1},
	"github.com/sethvargo/go-envconfig.Process":        {"go-envconfig", -1, -1},
	"github.com/sethvargo/go-envconfig.MustProcess":    {"go-envconfig", -1, -1},
}

func init() {
	// caarlos0/env, each major version: Parse(&cfg), ParseWithOptions(&cfg,
	// opts) and, since v10, ParseAs[Config]() and ParseAsWithOptions.
	for _, module := range []string{"github.com/caarlos0/env", "github.com/caarlos0/env/v6",
		"github.com/caarlos0/env/v7", "github.com/caarlos0/env/v8", "github.com/caarlos0/env/v9",
		"github.com/caarlos0/env/v10", "github.com/caarlos0/env/v11"} {
		envLoaders[module+".Parse"] = envLoader{"caarlos0", -1, -1}
		envLoaders[module+".ParseWithOptions"] = envLoader{"caarlos0", -1, 1}
		envLoaders[module+".ParseAs"] = envLoader{"caarlos0", -1, -1}
		envLoaders[module+".ParseAsWithOptions"] = envLoader{"caarlos0", -1, 0}
	}
}

// envType is a struct type a library sets from environment variables: how
// the library names them, and the prefix of every name in each place the
// type sits.
type envType struct {
	flavor   string
	prefixes map[string]bool
}

// envTypes holds each envType by typeKey.
var envTypes = map[string]*envType{}

// envField is how an env library reads one struct field: the variable's
// name (without the prefixes around it), the text it takes when the
// variable is unset (nil for none), and, for a field holding a struct,
// the prefix its own fields' names take. ok is false for a field the
// library does not read.
func envField(st *types.Struct, i int, flavor, prefix string) (name string, fallback *string, nested string, ok bool) {
	tags := reflect.StructTag(st.Tag(i))
	field := st.Field(i)
	text := func(key string) *string {
		if v, found := tags.Lookup(key); found {
			return &v
		}
		return nil
	}
	switch flavor {
	case "cleanenv":
		nested = prefix + tags.Get("env-prefix")
		if v := tags.Get("env"); v != "" {
			name = strings.TrimSpace(strings.Split(v, ",")[0])
		}
		return name, text("env-default"), nested, true
	case "caarlos0":
		nested = prefix + tags.Get("envPrefix")
		if v := tags.Get("env"); v != "" {
			name = strings.TrimSpace(strings.Split(v, ",")[0])
		}
		return name, text("envDefault"), nested, true
	case "go-envconfig":
		parts := strings.Split(tags.Get("env"), ",")
		name = strings.TrimSpace(parts[0])
		nested = prefix
		for _, option := range parts[1:] {
			option = strings.TrimSpace(option)
			if v, found := strings.CutPrefix(option, "default="); found {
				fallback = &v
			}
			if v, found := strings.CutPrefix(option, "prefix="); found {
				nested = prefix + v
			}
		}
		return name, fallback, nested, true
	case "envconfig":
		if tags.Get("ignored") == "true" {
			return "", nil, "", false
		}
		key := tags.Get("envconfig")
		if key == "" {
			key = field.Name()
		}
		key = strings.ToUpper(key)
		if prefix != "" {
			key = prefix + "_" + key
		}
		nested = key
		if field.Embedded() {
			nested = prefix
		}
		return key, text("default"), nested, true
	}
	return "", nil, "", false
}

// envRoot records t, and every struct type its fields hold, as an envType
// named by flavor with prefix.
func envRoot(t types.Type, flavor, prefix string) {
	if flavor == "envconfig" {
		prefix = strings.ToUpper(prefix)
	}
	var walk func(t types.Type, prefix string, depth int)
	walk = func(t types.Type, prefix string, depth int) {
		if depth > 8 {
			return
		}
		if p, ok := t.Underlying().(*types.Pointer); ok {
			t = p.Elem()
		}
		if k := typeKey(t); k != "" {
			e := envTypes[k]
			if e == nil {
				e = &envType{flavor, map[string]bool{}}
				envTypes[k] = e
			}
			if e.prefixes[prefix] {
				return
			}
			e.prefixes[prefix] = true
		}
		st, ok := t.Underlying().(*types.Struct)
		if !ok {
			return
		}
		for i := 0; i < st.NumFields(); i++ {
			if _, _, nested, ok := envField(st, i, flavor, prefix); ok {
				walk(st.Field(i).Type(), nested, depth+1)
			}
		}
	}
	walk(t, prefix, 0)
}

// envName is the environment variable a chain of struct fields reads
// (cfg.RabbitMQ.URL with `env:"RABBITMQ_URL"`), and the text it takes when
// the variable is unset, when the chain reads through an envType placed
// with one prefix; "" otherwise.
func envName(expr ast.Expr, info *types.Info) (string, *string) {
	type step struct {
		st *types.Struct
		i  int
		t  types.Type
	}
	var steps []step // outermost field first
	e := ast.Unparen(expr)
	for {
		sel, ok := e.(*ast.SelectorExpr)
		if !ok {
			break
		}
		s := info.Selections[sel]
		if s == nil || s.Kind() != types.FieldVal || len(s.Index()) != 1 {
			break
		}
		t := s.Recv()
		if p, ok := t.Underlying().(*types.Pointer); ok {
			t = p.Elem()
		}
		st, ok := t.Underlying().(*types.Struct)
		if !ok {
			break
		}
		steps = append(steps, step{st, s.Index()[0], t})
		e = ast.Unparen(sel.X)
	}
	for from := len(steps) - 1; from >= 0; from-- {
		env := envTypes[typeKey(steps[from].t)]
		if env == nil || len(env.prefixes) != 1 {
			continue
		}
		var prefix string
		for p := range env.prefixes {
			prefix = p
		}
		for i := from; i > 0; i-- {
			_, _, nested, ok := envField(steps[i].st, steps[i].i, env.flavor, prefix)
			if !ok {
				return "", nil
			}
			prefix = nested
		}
		name, fallback, _, ok := envField(steps[0].st, steps[0].i, env.flavor, prefix)
		if !ok || name == "" {
			return "", nil
		}
		if env.flavor != "envconfig" {
			name = prefix + name
		}
		return name, fallback
	}
	return "", nil
}

// configType is a struct type the repository decodes configuration into:
// the struct tag its decoder keys fields by, and the key path of each
// place it sits in the decoded documents.
type configType struct {
	tag      string
	prefixes map[string]bool
}

// configTypes holds each configType by typeKey.
var configTypes = map[string]*configType{}

// configKey is the key a decoder reading tag gives a struct field: the
// tag's name, else the field's name, lowercased; "-" when the decoder
// skips the field, "" when the field's own fields sit at its level
// (an embedded struct, or a mapstructure ",squash" / yaml ",inline" one).
func configKey(st *types.Struct, i int, tag string) string {
	tags := reflect.StructTag(st.Tag(i))
	names := []string{tag}
	if tag == "" {
		names = []string{"json", "yaml", "toml"}
	}
	name := ""
	for _, n := range names {
		if v, ok := tags.Lookup(n); ok {
			parts := strings.Split(v, ",")
			for _, option := range parts[1:] {
				if option == "squash" || option == "inline" {
					return ""
				}
			}
			name = parts[0]
			break
		}
	}
	if name == "-" {
		return "-"
	}
	if name == "" {
		if st.Field(i).Embedded() {
			return ""
		}
		name = st.Field(i).Name()
	}
	return strings.ToLower(name)
}

// configRoot records t, and every struct type its fields hold, as a
// configType decoded with tag at key path prefix.
func configRoot(t types.Type, tag, prefix string) {
	var walk func(t types.Type, prefix string, depth int)
	walk = func(t types.Type, prefix string, depth int) {
		if depth > 8 {
			return
		}
		if p, ok := t.Underlying().(*types.Pointer); ok {
			t = p.Elem()
		}
		if k := typeKey(t); k != "" {
			c := configTypes[k]
			if c == nil {
				c = &configType{tag, map[string]bool{}}
				configTypes[k] = c
			}
			if c.prefixes[prefix] {
				return
			}
			c.prefixes[prefix] = true
		}
		st, ok := t.Underlying().(*types.Struct)
		if !ok {
			return
		}
		for i := 0; i < st.NumFields(); i++ {
			key := configKey(st, i, tag)
			if key == "-" {
				continue
			}
			next := prefix
			if key != "" {
				next = joinKey(prefix, key)
			}
			walk(st.Field(i).Type(), next, depth+1)
		}
	}
	walk(t, prefix, 0)
}

func joinKey(prefix, key string) string {
	if prefix == "" {
		return key
	}
	return prefix + "." + key
}

// configPath is the key path, from the document's root, of the value a
// chain of struct fields reads (cfg.KafkaTopics.Orders.Name:
// "kafkatopics.orders.name") when the chain reads through a configType
// placed at one key path; "" otherwise. Keys come from the deepest such
// type of the chain (nearest the variable it starts from).
func configPath(expr ast.Expr, info *types.Info) string {
	type step struct {
		st *types.Struct
		i  int
		t  types.Type
	}
	var steps []step // outermost field first
	e := ast.Unparen(expr)
	for {
		sel, ok := e.(*ast.SelectorExpr)
		if !ok {
			break
		}
		s := info.Selections[sel]
		if s == nil || s.Kind() != types.FieldVal || len(s.Index()) != 1 {
			break
		}
		t := s.Recv()
		if p, ok := t.Underlying().(*types.Pointer); ok {
			t = p.Elem()
		}
		st, ok := t.Underlying().(*types.Struct)
		if !ok {
			break
		}
		steps = append(steps, step{st, s.Index()[0], t})
		e = ast.Unparen(sel.X)
	}
	for from := len(steps) - 1; from >= 0; from-- {
		c := configTypes[typeKey(steps[from].t)]
		if c == nil || len(c.prefixes) != 1 {
			continue
		}
		var path string
		for prefix := range c.prefixes {
			path = prefix
		}
		for i := from; i >= 0; i-- {
			key := configKey(steps[i].st, steps[i].i, c.tag)
			if key == "-" || key == "" {
				return ""
			}
			path = joinKey(path, key)
		}
		return path
	}
	return ""
}

// holdTypes adds t's named type and those its fields, elements and map
// values hold, by typeKey.
func holdTypes(t types.Type, into map[string]types.Type) {
	if k := typeKey(t); k != "" {
		if _, seen := into[k]; seen {
			return
		}
		into[k] = t
	}
	switch u := t.Underlying().(type) {
	case *types.Pointer:
		holdTypes(u.Elem(), into)
	case *types.Slice:
		holdTypes(u.Elem(), into)
	case *types.Array:
		holdTypes(u.Elem(), into)
	case *types.Map:
		holdTypes(u.Elem(), into)
	case *types.Struct:
		for i := 0; i < u.NumFields(); i++ {
			holdTypes(u.Field(i).Type(), into)
		}
	}
}

// taggedChain reports whether a json or yaml tag names a field of the
// chain of struct fields expr reads.
func taggedChain(expr ast.Expr, info *types.Info) bool {
	e := ast.Unparen(expr)
	for {
		sel, ok := e.(*ast.SelectorExpr)
		if !ok {
			return false
		}
		s := info.Selections[sel]
		if s == nil || s.Kind() != types.FieldVal || len(s.Index()) != 1 {
			return false
		}
		t := s.Recv()
		if p, ok := t.Underlying().(*types.Pointer); ok {
			t = p.Elem()
		}
		st, ok := t.Underlying().(*types.Struct)
		if !ok {
			return false
		}
		tag := reflect.StructTag(st.Tag(s.Index()[0]))
		if _, found := tag.Lookup("json"); found {
			return true
		}
		if _, found := tag.Lookup("yaml"); found {
			return true
		}
		e = ast.Unparen(sel.X)
	}
}

func fieldPath(expr ast.Expr, info *types.Info) string {
	keys := fieldKeys(expr, info)
	if len(keys) < 2 {
		return ""
	}
	return strings.Join(keys, ".")
}

// fieldKeys is the configuration key of each field of the chain of struct
// fields expr reads, outermost first: its json (else yaml) tag, else its
// name, lowercased.
func fieldKeys(expr ast.Expr, info *types.Info) []string {
	var keys []string
	e := ast.Unparen(expr)
	for {
		sel, ok := e.(*ast.SelectorExpr)
		if !ok {
			break
		}
		s := info.Selections[sel]
		if s == nil || s.Kind() != types.FieldVal || len(s.Index()) != 1 {
			break
		}
		t := s.Recv()
		if p, ok := t.Underlying().(*types.Pointer); ok {
			t = p.Elem()
		}
		st, ok := t.Underlying().(*types.Struct)
		if !ok {
			break
		}
		i := s.Index()[0]
		tag := reflect.StructTag(st.Tag(i))
		key, found := tag.Lookup("json")
		if !found {
			key = tag.Get("yaml")
		}
		key = strings.Split(key, ",")[0]
		if key == "-" {
			break
		}
		if key == "" {
			key = st.Field(i).Name()
		}
		keys = append([]string{strings.ToLower(key)}, keys...)
		e = ast.Unparen(sel.X)
	}
	return keys
}

// guard is a type assertion a "pass" fact's call sits behind: the call
// runs only when the value Ref names holds Type ("if p, ok := v.(*T); ok"
// or a type switch case naming one type).
type guard struct {
	Ref       string     `json:"ref"`
	Type      *namedType `json:"type,omitempty"`
	Interface bool       `json:"interface,omitempty"`
}

// typedArgument is an argument a "pass" fact's call gives an interface
// parameter (v any): the named type of what it holds, when its static
// type is not an interface itself.
type typedArgument struct {
	Ref       string     `json:"ref,omitempty"`
	Parameter string     `json:"parameter"`
	Type      *namedType `json:"type,omitempty"`
	Interface bool       `json:"interface,omitempty"`
	// The parameter's position in the callee's signature (interface_pass).
	Index int `json:"index,omitempty"`
}

// A field of a struct type declared in the module: the module's named
// types its type holds (through pointers, slices, arrays, maps, channels,
// type arguments and inline structs), and whether it holds an interface,
// whose dynamic type the static type does not give.
type structField struct {
	Name      string      `json:"name"`
	Line      int         `json:"line"`
	Embedded  bool        `json:"embedded,omitempty"`
	Types     []namedType `json:"types,omitempty"`
	Interface bool        `json:"interface,omitempty"`
}

type element struct {
	Key string `json:"key"`
	argument
}

// modelField is one field of a "model" fact.
type modelField struct {
	Name     string     `json:"name"`
	Embedded bool       `json:"embedded,omitempty"`
	Tag      string     `json:"tag,omitempty"`
	Line     int        `json:"line"`
	Column   int        `json:"column"`
	Kind     string     `json:"kind"`
	Type     *namedType `json:"type,omitempty"`
}

// gormKind says how GORM's schema parser takes a field of type t (through
// pointers): "value" when it gets a data type (a bool, number or string
// kind, []byte, time.Time or a type converting to it, or a type with a
// Value or GormDataType method); "struct" for another struct, an
// embedded struct or a relation; "many" for a slice of structs, a relation;
// "other" for anything else (no column unless a tag gives a type).
func gormKind(t types.Type) string {
	for {
		p, ok := types.Unalias(t).(*types.Pointer)
		if !ok {
			break
		}
		t = p.Elem()
	}
	for _, name := range []string{"Value", "GormDataType"} {
		if obj, _, _ := types.LookupFieldOrMethod(types.NewPointer(t), false, nil, name); obj != nil {
			if _, ok := obj.(*types.Func); ok {
				return "value"
			}
		}
	}
	switch u := t.Underlying().(type) {
	case *types.Basic:
		if u.Info()&(types.IsBoolean|types.IsInteger|types.IsFloat|types.IsString) != 0 {
			return "value"
		}
	case *types.Struct:
		// time.Time, or a type defined on it (its fields are time's).
		if u.NumFields() > 0 && u.Field(0).Pkg() != nil && u.Field(0).Pkg().Path() == "time" {
			return "value"
		}
		return "struct"
	case *types.Slice:
		if b, ok := u.Elem().Underlying().(*types.Basic); ok && b.Kind() == types.Byte {
			return "value"
		}
		elem := u.Elem()
		if p, ok := types.Unalias(elem).(*types.Pointer); ok {
			elem = p.Elem()
		}
		if _, ok := elem.Underlying().(*types.Struct); ok {
			return "many"
		}
	case *types.Array:
		if b, ok := u.Elem().Underlying().(*types.Basic); ok && b.Kind() == types.Byte {
			return "value"
		}
	}
	return "other"
}

type fact struct {
	Kind      string        `json:"kind"`
	File      string        `json:"file,omitempty"`
	Directory string        `json:"directory,omitempty"`
	Line      int           `json:"line,omitempty"`
	Column    int           `json:"column,omitempty"`
	Method    string        `json:"method,omitempty"`
	Declared  string        `json:"declared,omitempty"`
	Results   []string      `json:"results,omitempty"`
	Receiver  *namedType    `json:"receiver,omitempty"`
	Arguments []argument    `json:"arguments,omitempty"`
	Type      *namedType    `json:"type,omitempty"`
	Elements  []element     `json:"elements,omitempty"`
	Fields    []structField `json:"fields,omitempty"`
	Table     string        `json:"table,omitempty"`
	Package   string        `json:"package,omitempty"`
	Message   string        `json:"message,omitempty"`
	// The reference of a method call's receiver expression, and of the
	// variable or field the call's result is assigned to.
	Operand  string `json:"operand,omitempty"`
	Assigned string `json:"assigned,omitempty"`
	// "f:file:line:column" of a "pass" fact's callee.
	Callee string `json:"callee,omitempty"`
	// An environment lookup's call: the module function through which the
	// call reaches it (an environment helper, see environmentHelpers).
	Via string `json:"via,omitempty"`
	// The reference of the call itself ("c:..."), for a call or "new" fact.
	Self string `json:"self,omitempty"`
	// call: the reference of the call whose func literal argument the call
	// is written in (the group call around a route call).
	Inside string `json:"inside,omitempty"`
	// scoped: the index of the func parameter the method calls.
	CallbackParam int `json:"callback_param,omitempty"`
	// field_reads: the fields of its receiver a method reads, and the
	// methods it calls on its receiver.
	ReadFields []string `json:"read_fields,omitempty"`
	// call: the types of the callee's results, the protobuf messages its
	// arguments and results carry, and where its name is written; signature: the named types of a function's parameters and
	// results.
	ResultTypes []*namedType `json:"result_types,omitempty"`
	// Of a call through an interface the module declares: the import
	// paths of the types of the interface package's imports that
	// implement it (what the call may run).
	Implementers []string     `json:"implementers,omitempty"`
	Messages     []*namedType `json:"messages,omitempty"`
	NameLine     int          `json:"name_line,omitempty"`
	NameColumn   int          `json:"name_column,omitempty"`
	Types        []*namedType `json:"types,omitempty"`
	// model: its fields.
	ModelFields []modelField `json:"model_fields,omitempty"`
	// "pass": the arguments given to interface parameters.
	Typed []typedArgument `json:"typed,omitempty"`
	// "pass": the type assertions the call runs behind.
	Guards []guard `json:"guards,omitempty"`
	// protofile: the serialized FileDescriptorProto protoc-gen-go embeds
	// (RawDescriptor), the numbers of enums and messages it declares, and
	// Types, the Go type of each GoTypes entry (nil for map entries).
	Raw          []byte `json:"raw,omitempty"`
	Enums        int    `json:"enums,omitempty"`
	MessageCount int    `json:"message_count,omitempty"`
	// k8s_object: the object as it serializes (see objects).
	Object map[string]any `json:"object,omitempty"`
	// config_read: the configuration key path a chain of struct fields
	// reads (see configReads).
	Path string `json:"path,omitempty"`
	// constant_value: the string constant a name stands for (see
	// configReads).
	Value string `json:"value,omitempty"`
	// params: the reference of each parameter of a module function shaped
	// like a route registration (routeShaped), whether the last is
	// variadic, and the range variables over them; a call's: whether its
	// last argument is spread (f(xs...)).
	Params   []string   `json:"params,omitempty"`
	Variadic bool       `json:"variadic,omitempty"`
	Ranges   []rangeVar `json:"ranges,omitempty"`
	Ellipsis bool       `json:"ellipsis,omitempty"`
	// built: the fields of library types a module function's returned
	// struct literal sets from one of its parameters or from a field of
	// its receiver.
	Built []builtField `json:"built,omitempty"`
	// params: what each parameter can be in a route ("s" a string, "h" a
	// handler: a func or interface, or a slice or map of them).
	Kinds []string `json:"kinds,omitempty"`
	// record: the fields a struct literal of a route-record shaped module
	// type sets, each as the parts its value is made of.
	Record []recordField `json:"record,omitempty"`
	// serves_http: the route-shaped methods of a module type serving HTTP.
	Methods []string `json:"methods,omitempty"`
	// params: the method's receiver.
	Recv string `json:"recv,omitempty"`
	// constant_items: the elements of the []string literal of constants
	// a field holds (see configReads).
	Items []string `json:"items,omitempty"`
	// env_value: the text the code uses when the variable Key names is
	// unset (see configReads).
	Default *string `json:"default,omitempty"`
	// implements: the type, the interface, and each interface method with
	// the method of the type a call through it runs (see implementations).
	Implementer *declaredAt `json:"implementer,omitempty"`
	Interface   *declaredAt `json:"interface,omitempty"`
	Dispatches  []dispatch  `json:"dispatches,omitempty"`
	// jsonrpc_handle: Key is the JSON-RPC method a handler dispatches on
	// (see jsonrpcHandles).
	// k8s_metadata: an annotation, label or status condition key
	// ("annotation", "label", "condition"), whether the code writes it,
	// and the constant it is written as (see metadataUses).
	MetaKind string `json:"meta_kind,omitempty"`
	Key      string `json:"key,omitempty"`
	Writes   bool   `json:"writes,omitempty"`
	Constant string `json:"constant,omitempty"`
	// grpc_wire_call: the "/package.Service/Method" names the call sends.
	Wires []string `json:"wires,omitempty"`
	// instance: the type arguments of an instantiated generic type or
	// function (see instances).
	TypeArguments []typeArgument `json:"type_arguments,omitempty"`
}

// typeArgument is one type argument of an instance: a named type (through
// pointers, slices and arrays), or a type parameter of the declaration the
// instance is written in, by name and index.
type typeArgument struct {
	Type      *namedType `json:"type,omitempty"`
	Parameter string     `json:"parameter,omitempty"`
	Index     int        `json:"index,omitempty"`
}

// declaredAt is where a type or method is declared, its file relative to
// the module root (it may lie in another module of the repository, "../x").
type declaredAt struct {
	File   string `json:"file"`
	Line   int    `json:"line"`
	Column int    `json:"column"`
	Name   string `json:"name"`
}

type dispatch struct {
	From declaredAt `json:"from"`
	To   declaredAt `json:"to"`
}

func ignored(name string) bool {
	return strings.HasPrefix(name, "_") || strings.HasPrefix(name, ".") || name == "testdata" || name == "vendor"
}

// resolveImports makes the source importer find each package the go command
// would give it, asking the go command once for all of them.
//
// In module mode, go/build's Import runs `go list` for every import of a
// package outside the standard library, each time an imported file names
// it: thousands of go commands for a large module, each loading the whole
// module graph, which made up most of a gofacts run. The answer depends
// only on the import path (the command runs in the module's directory,
// whatever file imports it), so one `go list -deps -test ./...` gives the
// directory of every package the module and its tests import, and a path
// it does not name is asked of the go command once, as Import would.
//
// go/build looks a package up in GOROOT and then in each GOPATH directory
// with its JoinPath; with JoinPath set it never runs the go command itself.
// GOPATH names a directory that does not exist, and JoinPath answers its
// src/<import path> with the directory the go command gave.
func resolveImports() {
	ctxt := &build.Default
	if ctxt.GOROOT == "" {
		return // go/build would not run the go command either
	}
	goCmd := filepath.Join(ctxt.GOROOT, "bin", "go")
	cgo := "0"
	if ctxt.CgoEnabled {
		cgo = "1"
	}
	env := append(os.Environ(),
		"GOOS="+ctxt.GOOS, "GOARCH="+ctxt.GOARCH, "GOROOT="+ctxt.GOROOT,
		"GOPATH="+ctxt.GOPATH, "CGO_ENABLED="+cgo)
	list := func(args ...string) string {
		cmd := exec.Command(goCmd, append([]string{"list", "-e", "-compiler=" + ctxt.Compiler,
			"-tags=" + strings.Join(ctxt.BuildTags, ","), "-installsuffix=" + ctxt.InstallSuffix}, args...)...)
		cmd.Env = env
		output, _ := cmd.Output()
		return string(output)
	}
	dirs := map[string]string{}
	listedDirs = dirs
	// Import uses the directory go list gives and ignores its error; with no
	// directory the package is not found.
	for _, line := range strings.Split(list("-deps", "-test", "-f={{.ImportPath}}\t{{.Dir}}", "./..."), "\n") {
		path, dir, ok := strings.Cut(line, "\t")
		if ok && dir != "" && !strings.Contains(path, " ") && !strings.HasSuffix(path, ".test") {
			dirs[path] = dir
		}
	}
	gopath := filepath.Join(os.TempDir(), "gofacts-no-gopath", strconv.Itoa(os.Getpid()))
	missing := filepath.Join(gopath, "missing")
	ctxt.GOPATH = gopath
	ctxt.JoinPath = func(elem ...string) string {
		if len(elem) != 3 || elem[0] != gopath || elem[1] != "src" {
			return filepath.Join(elem...)
		}
		dir, known := dirs[elem[2]]
		if !known {
			dir, _, _ = strings.Cut(list("-f={{.Dir}}", "--", elem[2]), "\n")
			dirs[elem[2]] = dir
		}
		if dir == "" {
			return missing
		}
		return dir
	}
}

// sourceImporter type-checks imported packages from source as
// go/internal/srcimporter does (function bodies skipped, a package with a
// hard type error yields no package), but keeps every result, failures
// included. srcimporter forgets a package whose check failed, so every
// package importing it checks it again, with everything below it: a
// broken package low in the dependency graph (a stray copy of a file, a
// dependency needing a newer Go) then costs time and memory exponential in
// the graph's depth. One importer checks every package, so each has one
// identity. A package's cgo files are checked as the module's own are
// (FakeImportC: what C declares is not resolved) rather than run through
// cgo.
type sourceImporter struct {
	fset     *token.FileSet
	packages map[string]*sourceResult
}

type sourceResult struct {
	pkg  *types.Package
	err  error
	done bool
}

func (s *sourceImporter) Import(path string) (*types.Package, error) {
	return s.ImportFrom(path, ".", 0)
}

func (s *sourceImporter) ImportFrom(path, dir string, _ types.ImportMode) (*types.Package, error) {
	if abs, err := filepath.Abs(dir); err == nil {
		dir = abs
	}
	found, err := build.Default.Import(path, dir, 0)
	if err != nil {
		return nil, err
	}
	if found.ImportPath == "unsafe" {
		return types.Unsafe, nil
	}
	if r, ok := s.packages[found.ImportPath]; ok {
		if !r.done {
			return nil, fmt.Errorf("import cycle through package %q", found.ImportPath)
		}
		return r.pkg, r.err
	}
	r := &sourceResult{}
	s.packages[found.ImportPath] = r
	defer func() { r.done = true }()
	var files []*ast.File
	for _, name := range append(append([]string{}, found.GoFiles...), found.CgoFiles...) {
		file, err := parser.ParseFile(s.fset, filepath.Join(found.Dir, name), nil, parser.SkipObjectResolution)
		if err != nil {
			r.err = err
			return nil, err
		}
		files = append(files, file)
	}
	var hard error
	conf := types.Config{
		IgnoreFuncBodies: true,
		FakeImportC:      len(found.CgoFiles) > 0,
		Importer:         s,
		Sizes:            types.SizesFor(build.Default.Compiler, build.Default.GOARCH),
		Error: func(err error) {
			if e, ok := err.(types.Error); hard == nil && (!ok || !e.Soft) {
				hard = err
			}
		},
	}
	pkg, err := conf.Check(found.ImportPath, s.fset, files, nil)
	switch {
	case hard != nil:
		r.err = fmt.Errorf("type-checking package %q failed (%v)", found.ImportPath, hard)
	case err != nil:
		r.pkg, r.err = pkg, fmt.Errorf("type-checking package %q failed (%v)", found.ImportPath, err)
	default:
		r.pkg = pkg
	}
	return r.pkg, r.err
}

type importerFunc func(path string) (*types.Package, error)

func (f importerFunc) Import(path string) (*types.Package, error) { return f(path) }

type checkedPackage struct {
	pkg   *types.Package
	info  *types.Info
	files []*ast.File
}

// loaderDependencies checks, from their source, the packages outside the
// module that the module's packages import and that themselves import a
// decoder or configuration library (decoderPackages, configLoaders,
// envLoaders), with their imports resolved by imp: where a library's own
// function or method hands the value it is given to such a library.
func loaderDependencies(units []*checkedPackage, fset *token.FileSet, parse func(string) map[string][]*ast.File, imp types.Importer) []*checkedPackage {
	loads := func(path string) bool {
		if _, ok := moduleModel(decoderPackages, path, ""); ok {
			return true
		}
		for _, table := range []map[string]bool{loaderPackages(configLoaders), loaderPackages(envLoaders)} {
			if table[path] {
				return true
			}
		}
		return false
	}
	own := map[*types.Package]bool{}
	for _, c := range units {
		own[c.pkg] = true
	}
	seen := map[string]bool{}
	var found []*checkedPackage
	var paths []*types.Package
	for _, c := range units {
		for _, dep := range c.pkg.Imports() {
			if own[dep] || seen[dep.Path()] || !strings.Contains(strings.SplitN(dep.Path(), "/", 2)[0], ".") || loads(dep.Path()) {
				continue
			}
			seen[dep.Path()] = true
			paths = append(paths, dep)
		}
	}
	sort.Slice(paths, func(i, j int) bool { return paths[i].Path() < paths[j].Path() })
	for _, dep := range paths {
		uses := false
		for _, i := range dep.Imports() {
			if loads(i.Path()) {
				uses = true
				break
			}
		}
		if !uses {
			continue
		}
		dir := ""
		for _, name := range dep.Scope().Names() {
			if pos := dep.Scope().Lookup(name).Pos(); pos.IsValid() {
				dir = filepath.Dir(fset.Position(pos).Filename)
				break
			}
		}
		if dir == "" {
			continue
		}
		var files []*ast.File
		for _, file := range parse(dir)[dep.Name()] {
			if !strings.HasSuffix(fset.Position(file.Pos()).Filename, "_test.go") {
				files = append(files, file)
			}
		}
		if len(files) == 0 {
			continue
		}
		info := &types.Info{
			Types:      map[ast.Expr]types.TypeAndValue{},
			Defs:       map[*ast.Ident]types.Object{},
			Uses:       map[*ast.Ident]types.Object{},
			Selections: map[*ast.SelectorExpr]*types.Selection{},
			Instances:  map[*ast.Ident]types.Instance{},
		}
		conf := types.Config{FakeImportC: true, Importer: imp, Error: func(error) {}}
		pkg, _ := conf.Check(dep.Path(), fset, files, info)
		if pkg != nil {
			found = append(found, &checkedPackage{pkg, info, files})
		}
	}
	return found
}

// loaderPackages is the import paths of a table of library calls keyed
// "path.Function".
func loaderPackages[T any](table map[string]T) map[string]bool {
	found := map[string]bool{}
	for k := range table {
		found[k[:strings.LastIndex(k, ".")]] = true
	}
	return found
}

func main() {
	root, err := filepath.Abs(os.Args[1])
	if err != nil {
		panic(err)
	}
	out := bufio.NewWriter(os.Stdout)
	defer out.Flush()
	emit := func(f fact) {
		data, _ := json.Marshal(f)
		out.Write(data)
		out.WriteByte('\n')
	}
	dirs := []string{}
	filepath.WalkDir(root, func(path string, entry fs.DirEntry, err error) error {
		if err != nil {
			return nil
		}
		if entry.IsDir() {
			if path != root && ignored(entry.Name()) {
				return filepath.SkipDir
			}
			if path != root {
				if _, err := os.Stat(filepath.Join(path, "go.mod")); err == nil {
					return filepath.SkipDir
				}
			}
			dirs = append(dirs, path)
		}
		return nil
	})
	sort.Strings(dirs)
	module := ""
	// Paths a replace directive maps elsewhere (a nested module at
	// ../x-api/go): the go command resolves those, not the module's tree.
	var replaced []string
	if data, err := os.ReadFile(filepath.Join(root, "go.mod")); err == nil {
		inBlock := false
		for _, line := range strings.Split(string(data), "\n") {
			fields := strings.Fields(strings.SplitN(line, "//", 2)[0])
			if len(fields) == 2 && fields[0] == "module" {
				module = strings.Trim(fields[1], `"`)
			}
			switch {
			case len(fields) >= 2 && fields[0] == "replace" && fields[1] == "(":
				inBlock = true
			case inBlock && len(fields) == 1 && fields[0] == ")":
				inBlock = false
			case len(fields) >= 3 && fields[0] == "replace":
				replaced = append(replaced, strings.Trim(fields[1], `"`))
			case inBlock && len(fields) >= 2:
				replaced = append(replaced, strings.Trim(fields[0], `"`))
			}
		}
	}
	isReplaced := func(path string) bool {
		for _, old := range replaced {
			if path == old || strings.HasPrefix(path, old+"/") {
				return true
			}
		}
		return false
	}
	fset := token.NewFileSet()
	resolveImports()
	source := &sourceImporter{fset: fset, packages: map[string]*sourceResult{}}
	libraryImporter = source
	parsed := map[string]map[string][]*ast.File{}
	parse := func(dir string) map[string][]*ast.File {
		if groups, ok := parsed[dir]; ok {
			return groups
		}
		groups := map[string][]*ast.File{}
		entries, _ := os.ReadDir(dir)
		for _, entry := range entries {
			if entry.IsDir() || !strings.HasSuffix(entry.Name(), ".go") {
				continue
			}
			if match, err := build.Default.MatchFile(dir, entry.Name()); err != nil || !match {
				continue
			}
			file, err := parser.ParseFile(fset, filepath.Join(dir, entry.Name()), nil, parser.SkipObjectResolution)
			if err != nil {
				continue
			}
			groups[file.Name.Name] = append(groups[file.Name.Name], file)
		}
		parsed[dir] = groups
		return groups
	}
	checked := map[string]*checkedPackage{}
	var check func(dir, name string, tests bool) *checkedPackage
	var imp importerFunc = func(path string) (*types.Package, error) {
		if module != "" && (path == module || strings.HasPrefix(path, module+"/")) && !isReplaced(path) {
			dir := filepath.Join(root, filepath.FromSlash(strings.TrimPrefix(strings.TrimPrefix(path, module), "/")))
			names := []string{}
			for name := range parse(dir) {
				if !strings.HasSuffix(name, "_test") && name != "main" {
					names = append(names, name)
				}
			}
			if len(names) == 1 {
				if c := check(dir, names[0], false); c != nil && c.pkg != nil {
					return c.pkg, nil
				}
			}
			return nil, fmt.Errorf("no package in %s", dir)
		}
		return source.Import(path)
	}
	check = func(dir, name string, tests bool) *checkedPackage {
		key := fmt.Sprintf("%s\x00%s\x00%v", dir, name, tests)
		if c, ok := checked[key]; ok {
			return c
		}
		checked[key] = nil // an import cycle yields nil
		var files []*ast.File
		for _, file := range parse(dir)[name] {
			if tests || !strings.HasSuffix(fset.Position(file.Pos()).Filename, "_test.go") {
				files = append(files, file)
			}
		}
		info := &types.Info{
			Types:      map[ast.Expr]types.TypeAndValue{},
			Defs:       map[*ast.Ident]types.Object{},
			Uses:       map[*ast.Ident]types.Object{},
			Selections: map[*ast.SelectorExpr]*types.Selection{},
			Instances:  map[*ast.Ident]types.Instance{},
		}
		var problems []string
		conf := types.Config{
			// import "C" in the module's own cgo files: C.x is not resolved.
			FakeImportC: true,
			Importer:    imp,
			Error:       func(err error) { problems = append(problems, err.Error()) },
		}
		path := name
		if module != "" && !strings.HasSuffix(name, "_test") {
			rel, _ := filepath.Rel(root, dir)
			path = strings.TrimSuffix(module+"/"+filepath.ToSlash(rel), "/.")
		}
		pkg, _ := conf.Check(path, fset, files, info)
		c := &checkedPackage{pkg, info, files}
		if tests && len(problems) > 0 {
			rel, _ := filepath.Rel(root, dir)
			emit(fact{Kind: "error", Directory: filepath.ToSlash(rel), Package: name, Message: fmt.Sprintf("%d type errors, first: %s", len(problems), problems[0])})
		}
		checked[key] = c
		return c
	}
	where := func(pos token.Pos) (string, int, int) {
		// Where the text is in the file read, //line directives of
		// generated code aside (they name the template's lines, with no
		// column).
		p := fset.PositionFor(pos, false)
		rel, err := filepath.Rel(root, p.Filename)
		if err != nil || strings.HasPrefix(rel, "..") {
			return "", p.Line, p.Column
		}
		return filepath.ToSlash(rel), p.Line, p.Column
	}
	named := func(t types.Type) *namedType {
		for {
			switch u := t.(type) {
			case *types.Pointer:
				t = u.Elem()
				continue
			case *types.Slice:
				t = u.Elem()
				continue
			case *types.Array:
				t = u.Elem()
				continue
			}
			break
		}
		n, ok := types.Unalias(t).(*types.Named)
		if !ok || n.Obj().Pkg() == nil {
			return nil
		}
		file, line, _ := where(n.Obj().Pos())
		return &namedType{Package: n.Obj().Pkg().Path(), Name: n.Obj().Name(), File: file, Line: line}
	}
	var units []*checkedPackage
	for _, dir := range dirs {
		groups := parse(dir)
		names := []string{}
		for name := range groups {
			names = append(names, name)
		}
		sort.Strings(names)
		for _, name := range names {
			if c := check(dir, name, true); c != nil && c.pkg != nil {
				units = append(units, c)
			}
		}
	}
	key := func(fn *types.Func) string {
		if fn == nil {
			return ""
		}
		f, line, column := where(fn.Pos())
		if f == "" {
			return ""
		}
		return fmt.Sprintf("f:%s:%d:%d", f, line, column)
	}
	var sources []environmentSource
	for _, c := range units {
		sources = append(sources, environmentSource{c.files, c.info})
	}
	helpers := environmentHelpers(sources, key)
	helperResults(sources, key, helpers)
	environmentTables(sources, where, emit)
	factories := literalFactories(sources, key, where)
	// Variables written once anywhere the module's code was checked: a
	// handler held in another package's variable (middleware.ReqSignedIn)
	// is read from that package's declaration.
	var everyChecked []environmentSource
	for _, c := range checked {
		if c != nil && c.pkg != nil {
			everyChecked = append(everyChecked, environmentSource{c.files, c.info})
		}
	}
	heldValues := onceWritten(everyChecked)
	defaults := environmentDefaults(sources, key, where)
	ev := newObjectEval(func(pos token.Pos) string {
		f, line, column := where(pos)
		return fmt.Sprintf("%s:%d:%d", f, line, column)
	})
	for _, c := range checked {
		if c != nil && c.pkg != nil {
			ev.add(c.files, c.info)
		}
	}
	var packages []*types.Package
	generatedFiles := map[string]bool{}
	for _, c := range checked {
		if c != nil && c.pkg != nil {
			packages = append(packages, c.pkg)
			for _, file := range c.files {
				if generatedSource(fset.Position(file.Pos()).Filename) {
					f, _, _ := where(file.Pos())
					generatedFiles[f] = true
				}
			}
		}
	}
	sort.Slice(packages, func(i, j int) bool { return packages[i].Path() < packages[j].Path() })
	objects := &objectEmitter{ev, emit, where, map[string]bool{}, map[string]bool{}, map[string]bool{}}
	held := map[string]types.Type{}
	// The module's dependencies that load configuration for their callers
	// (a framework's Parse(obj any) handing obj to viper): each package the
	// module imports that itself imports a decoder or configuration
	// library, checked from its source so its wrappers are found as the
	// module's are, keyed by file position (dependencyKey).
	dependencies := loaderDependencies(units, fset, parse, imp)
	dependencyKey := func(fn *types.Func) string {
		if k := key(fn); k != "" {
			return k
		}
		if fn == nil || !fn.Pos().IsValid() {
			return ""
		}
		p := fset.Position(fn.Pos())
		return fmt.Sprintf("d:%s:%d:%d", p.Filename, p.Line, p.Column)
	}
	dependencyTypes := map[string]types.Type{}
	for round := 0; round < 3; round++ {
		grew := false
		for _, c := range dependencies {
			grew = decodedTypes(c.files, c.info, dependencyTypes, dependencyKey) || grew
		}
		if !grew {
			break
		}
	}
	// Until no new decodeWrapper turns up (a wrapper of a wrapper), at
	// most a few rounds.
	for round := 0; round < 6; round++ {
		grew := false
		for _, c := range units {
			grew = decodedTypes(c.files, c.info, held, dependencyKey) || grew
		}
		if !grew {
			break
		}
	}
	for k := range held {
		decodedConfig[k] = true
	}
	written := writtenFields(sources, key, helpers, defaults, where)
	for _, c := range units {
		fieldValues(c.files, c.info, c.pkg, packageValues(c.files, c.info, c.pkg))
		returningMethods(c.files, c.info)
		stringFunctions(c.files, c.info)
		indexCalls(c.files, c.info, fset)
	}
	for _, c := range units {
		fixed := packageValues(c.files, c.info, c.pkg)
		for _, file := range c.files {
			f, _, _ := where(file.Pos())
			emit(fact{Kind: "file", File: f, Package: c.pkg.Name()})
			facts(file, c.info, emit, where, named, c.pkg.Path(), fixed, helpers, factories, defaults, written, heldValues)
			configReads(file, c.info, emit, where, helpers, written)
			metadataUses(file, c.info, emit, where, fixed)
			jsonrpcHandles(file, c.info, emit, where, fixed)
			listenAddresses(file, c.info, emit, where, fixed)
		}
	}
	wireContracts(checked, units, generatedFiles, emit, where, named)
	implementedServers(packages, func(file string) bool { return generatedFiles[file] }, emit, where)
	// Every package the module checked, test variants included: a test
	// variant imports the other packages' non-test variants, as they do, so
	// each variant is a consistent set of types (a fake in a _test.go file
	// is read too). A pair both variants give is read once.
	keys := make([]string, 0, len(checked))
	for k := range checked {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	var own []*types.Package
	for _, k := range keys {
		if c := checked[k]; c != nil && c.pkg != nil {
			own = append(own, c.pkg)
		}
	}
	implementations(own, root, fset, emit)
	for _, c := range units {
		for _, file := range c.files {
			objects.literals(file, c.info)
		}
	}
	objects.spread()
	for _, c := range units {
		for _, file := range c.files {
			objects.calls(file, c.info)
		}
	}
	seenMethods := map[string]bool{}
	withMethods := map[string]bool{}
	for _, k := range keys {
		if c := checked[k]; c != nil && c.pkg != nil {
			constantMethods(c.files, c.info, emit, where, named, seenMethods, withMethods)
		}
	}
	builderTables(units, emit, where, named, key)
	heldTables(units, emit, where, named)
	libraryEnv(units, root, module, emit, where)
	seenArguments := map[string]bool{}
	for _, k := range keys {
		if c := checked[k]; c != nil && c.pkg != nil {
			argumentTypes(c.files, c.info, emit, where, named, withMethods, seenArguments)
		}
	}
	templateReads(units, root, emit, where, named)
	dependencyProtoFiles(own, root, module, isReplaced, fset, source, emit)
}

// dependencyProtoFiles emits a "protodependency" fact for each
// protoimpl.TypeBuilder in the protoc-gen-go output (.pb.go files) of a
// package the module imports from another module: the serialized
// FileDescriptorProto it embeds, under the package's import path. Services
// whose .proto files live in a shared module the repository only depends on
// (a published API module, a generated SDK) are declared there.
func dependencyProtoFiles(own []*types.Package, root, module string, isReplaced func(string) bool, fset *token.FileSet, source types.Importer, emit func(fact)) {
	seen := map[string]bool{}
	var paths []string
	for _, pkg := range own {
		for _, imported := range pkg.Imports() {
			path := imported.Path()
			if seen[path] || (module != "" && (path == module || strings.HasPrefix(path, module+"/")) && !isReplaced(path)) {
				continue
			}
			seen[path] = true
			paths = append(paths, path)
		}
	}
	sort.Strings(paths)
	for _, path := range paths {
		found, err := build.Default.Import(path, root, 0)
		if err != nil || found.Goroot {
			continue
		}
		generated := false
		for _, name := range found.GoFiles {
			if strings.HasSuffix(name, ".pb.go") {
				generated = true
				break
			}
		}
		if !generated {
			continue
		}
		var files []*ast.File
		for _, name := range found.GoFiles {
			file, err := parser.ParseFile(fset, filepath.Join(found.Dir, name), nil, parser.SkipObjectResolution)
			if err == nil {
				files = append(files, file)
			}
		}
		info := &types.Info{
			Types: map[ast.Expr]types.TypeAndValue{},
			Defs:  map[*ast.Ident]types.Object{},
			Uses:  map[*ast.Ident]types.Object{},
		}
		conf := types.Config{FakeImportC: true, Importer: source, Error: func(error) {}}
		conf.Check(path, fset, files, info)
		for _, file := range files {
			name := filepath.Base(fset.Position(file.Pos()).Filename)
			if !strings.HasSuffix(name, ".pb.go") {
				continue
			}
			at := path + "/" + name
			where := func(pos token.Pos) (string, int, int) {
				p := fset.PositionFor(pos, false)
				return at, p.Line, p.Column
			}
			protoFiles(file, info, func(f fact) {
				f.Kind = "protodependency"
				f.Package = path
				f.Types = nil
				emit(f)
			}, where, func(types.Type) *namedType { return nil })
		}
	}
}

// builderTableMethods are the query builder methods and package functions
// whose first argument names a table.
var builderTableMethods = map[string]bool{
	"From": true, "Join": true, "LeftJoin": true, "RightJoin": true, "InnerJoin": true,
	"CrossJoin": true, "FullJoin": true, "FullOuterJoin": true, "JoinClause": true,
	"Insert": true, "Replace": true, "Into": true, "Update": true, "Table": true, "Delete": true,
	"InsertInto": true, "ReplaceInto": true, "DeleteFrom": true,
}

// isQueryBuilder reports whether a package is a SQL query builder: squirrel,
// goqu, or one with squirrel's API (queryBuilderShape).
var implementersSeen = map[*types.Interface][]string{}

// importedImplementers is the import paths of the packages, among those
// pkg (the interface's own) imports, declaring a named type that
// implements iface (or whose pointer does): a module interface over a
// library's types (a store's interface sqlx's DB and Tx satisfy).
func importedImplementers(iface *types.Interface, pkg *types.Package) []string {
	if pkg == nil || iface.NumMethods() == 0 {
		return nil
	}
	if found, ok := implementersSeen[iface]; ok {
		return found
	}
	found := []string{}
	for _, imported := range pkg.Imports() {
		scope := imported.Scope()
		for _, name := range scope.Names() {
			tn, ok := scope.Lookup(name).(*types.TypeName)
			if !ok || !tn.Exported() || tn.IsAlias() || types.IsInterface(tn.Type()) {
				continue
			}
			if types.Implements(tn.Type(), iface) || types.Implements(types.NewPointer(tn.Type()), iface) {
				found = append(found, imported.Path())
				break
			}
		}
	}
	sort.Strings(found)
	implementersSeen[iface] = found
	return found
}

func isQueryBuilder(pkg *types.Package) bool {
	if pkg == nil {
		return false
	}
	path := pkg.Path()
	return path == "github.com/Masterminds/squirrel" || path == "github.com/doug-martin/goqu" ||
		strings.HasPrefix(path, "github.com/doug-martin/goqu/") || queryBuilderShape(pkg)
}

// tableUse is a query builder call in a module function whose table is one
// of the function's string parameters.
type tableUse struct {
	index    int
	method   string
	declared string
	receiver *namedType
}

// builderTables emits a "builder_table" fact for each call of a module
// function that passes a query builder call's table on (a wrapper:
// func Insert(into string) sq.InsertBuilder { return sq.Insert(into) }):
// where the call is, the text its argument for that parameter has (a
// constant), the builder method, its package and its receiver's type, and
// the wrapper (Callee). One level: a wrapper of a wrapper gives none.
func builderTables(units []*checkedPackage, emit func(fact), where func(token.Pos) (string, int, int), named func(types.Type) *namedType, key func(*types.Func) string) {
	// By declaration (key): each package checks its imports on its own.
	wrappers := map[string][]tableUse{}
	for _, c := range units {
		for _, file := range c.files {
			for _, decl := range file.Decls {
				fd, ok := decl.(*ast.FuncDecl)
				if !ok || fd.Body == nil {
					continue
				}
				fn, _ := c.info.Defs[fd.Name].(*types.Func)
				if fn == nil {
					continue
				}
				params := map[*types.Var]int{}
				sig := fn.Type().(*types.Signature)
				for i := 0; i < sig.Params().Len(); i++ {
					if b, ok := sig.Params().At(i).Type().Underlying().(*types.Basic); ok && b.Kind() == types.String {
						params[sig.Params().At(i)] = i
					}
				}
				if len(params) == 0 {
					continue
				}
				ast.Inspect(fd.Body, func(n ast.Node) bool {
					call, ok := n.(*ast.CallExpr)
					if !ok || len(call.Args) == 0 {
						return true
					}
					sel, ok := call.Fun.(*ast.SelectorExpr)
					if !ok || !builderTableMethods[sel.Sel.Name] {
						return true
					}
					callee, ok := c.info.Uses[sel.Sel].(*types.Func)
					if !ok || !isQueryBuilder(callee.Pkg()) {
						return true
					}
					id, ok := ast.Unparen(call.Args[0]).(*ast.Ident)
					if !ok {
						return true
					}
					v, ok := c.info.Uses[id].(*types.Var)
					if !ok {
						return true
					}
					index, ok := params[v]
					if !ok {
						return true
					}
					use := tableUse{index: index, method: sel.Sel.Name, declared: callee.Pkg().Path()}
					if recv := callee.Type().(*types.Signature).Recv(); recv != nil {
						use.receiver = named(recv.Type())
					}
					if k := key(fn); k != "" {
						wrappers[k] = append(wrappers[k], use)
					}
					return true
				})
			}
		}
	}
	if len(wrappers) == 0 {
		return
	}
	for _, c := range units {
		for _, file := range c.files {
			ast.Inspect(file, func(n ast.Node) bool {
				call, ok := n.(*ast.CallExpr)
				if !ok {
					return true
				}
				var ident *ast.Ident
				switch f := ast.Unparen(call.Fun).(type) {
				case *ast.Ident:
					ident = f
				case *ast.SelectorExpr:
					ident = f.Sel
				default:
					return true
				}
				fn, ok := c.info.Uses[ident].(*types.Func)
				if !ok {
					return true
				}
				uses := wrappers[key(fn.Origin())]
				for _, use := range uses {
					if use.index >= len(call.Args) {
						continue
					}
					tv, ok := c.info.Types[call.Args[use.index]]
					if !ok || tv.Value == nil || tv.Value.Kind() != constant.String {
						continue
					}
					f, line, column := where(call.Pos())
					emit(fact{
						Kind: "builder_table", File: f, Line: line, Column: column,
						Method: use.method, Declared: use.declared, Receiver: use.receiver,
						Value: constant.StringVal(tv.Value), Callee: key(fn.Origin()),
					})
				}
				return true
			})
		}
	}
}

// valueAt is an expression and the type information of its package.
type valueAt struct {
	expr ast.Expr
	info *types.Info
}

// tableEval follows a query builder call's table, or the builder a call
// continues, back to where the code names it: constants, local and package
// variables (every value assigned), struct fields (the field of the literal
// the value is, else the one value every write gives it), the one result of
// a module function, and goqu's T(name) (with As). Packages are checked on
// their own, so objects are keyed by declaration position.
type tableEval struct {
	where  func(token.Pos) (string, int, int)
	vars   map[string][]valueAt // variables and fields, by declaration
	funcs  map[string]valueAt   // a module function's one returned expression
	params map[string]bool      // parameters, by declaration
}

func (t *tableEval) pos(p token.Pos) string {
	f, line, column := t.where(p)
	if f == "" {
		return ""
	}
	return fmt.Sprintf("%s:%d:%d", f, line, column)
}

func (t *tableEval) index(units []*checkedPackage) {
	for _, c := range units {
		info := c.info
		record := func(obj types.Object, value ast.Expr) {
			if obj == nil {
				return
			}
			if k := t.pos(obj.Pos()); k != "" {
				t.vars[k] = append(t.vars[k], valueAt{value, info})
			}
		}
		for _, file := range c.files {
			ast.Inspect(file, func(node ast.Node) bool {
				switch n := node.(type) {
				case *ast.FuncDecl:
					fn, _ := info.Defs[n.Name].(*types.Func)
					if fn == nil {
						return true
					}
					sig := fn.Type().(*types.Signature)
					for i := 0; i < sig.Params().Len(); i++ {
						t.params[t.pos(sig.Params().At(i).Pos())] = true
					}
					if n.Body == nil || len(n.Body.List) == 0 {
						return true
					}
					var results []ast.Expr
					returns := 0
					ast.Inspect(n.Body, func(m ast.Node) bool {
						if _, ok := m.(*ast.FuncLit); ok {
							return false
						}
						if r, ok := m.(*ast.ReturnStmt); ok {
							returns++
							if len(r.Results) > 0 {
								results = append(results, r.Results[0])
							}
						}
						return true
					})
					if returns == 1 && len(results) == 1 {
						t.funcs[t.pos(fn.Pos())] = valueAt{results[0], info}
					}
				case *ast.AssignStmt:
					if len(n.Lhs) != len(n.Rhs) || (n.Tok != token.ASSIGN && n.Tok != token.DEFINE) {
						return true
					}
					for i, lhs := range n.Lhs {
						switch l := ast.Unparen(lhs).(type) {
						case *ast.Ident:
							obj := info.Defs[l]
							if obj == nil {
								obj = info.Uses[l]
							}
							record(obj, n.Rhs[i])
						case *ast.SelectorExpr:
							if sel := info.Selections[l]; sel != nil && sel.Kind() == types.FieldVal {
								record(sel.Obj(), n.Rhs[i])
							}
						}
					}
				case *ast.ValueSpec:
					if len(n.Names) == len(n.Values) {
						for i, id := range n.Names {
							record(info.Defs[id], n.Values[i])
						}
					}
				case *ast.CompositeLit:
					st, ok := info.TypeOf(n).Underlying().(*types.Struct)
					if !ok {
						return true
					}
					for i, el := range n.Elts {
						if kv, ok := el.(*ast.KeyValueExpr); ok {
							if id, ok := kv.Key.(*ast.Ident); ok {
								for j := 0; j < st.NumFields(); j++ {
									if st.Field(j).Name() == id.Name {
										record(st.Field(j), kv.Value)
									}
								}
							}
						} else if i < st.NumFields() {
							record(st.Field(i), el)
						}
					}
				}
				return true
			})
		}
	}
}

// values are what a variable or field (by its object) holds: nil when a
// parameter or not known.
func (t *tableEval) values(obj types.Object) []valueAt {
	k := t.pos(obj.Pos())
	if k == "" || t.params[k] {
		return nil
	}
	return t.vars[k]
}

// literal is the composite literal an expression is (through &, variables
// and fields holding one value, and a module function's one result).
func (t *tableEval) literal(e ast.Expr, info *types.Info, depth int) (*ast.CompositeLit, *types.Info) {
	if depth > 8 {
		return nil, nil
	}
	switch x := ast.Unparen(e).(type) {
	case *ast.CompositeLit:
		return x, info
	case *ast.UnaryExpr:
		if x.Op == token.AND {
			return t.literal(x.X, info, depth+1)
		}
	case *ast.Ident, *ast.SelectorExpr:
		if obj := t.object(x, info); obj != nil {
			if vs := t.values(obj); len(vs) == 1 {
				return t.literal(vs[0].expr, vs[0].info, depth+1)
			}
		}
	case *ast.CallExpr:
		if fn, ok := info.Uses[identOf(x.Fun)].(*types.Func); ok {
			if r, ok := t.funcs[t.pos(fn.Origin().Pos())]; ok {
				return t.literal(r.expr, r.info, depth+1)
			}
		}
	}
	return nil, nil
}

// object is the variable or field an identifier or selector names.
func (t *tableEval) object(e ast.Expr, info *types.Info) types.Object {
	switch x := e.(type) {
	case *ast.Ident:
		if v, ok := info.Uses[x].(*types.Var); ok {
			return v
		}
	case *ast.SelectorExpr:
		if sel := info.Selections[x]; sel != nil {
			if sel.Kind() == types.FieldVal {
				return sel.Obj()
			}
			return nil
		}
		if v, ok := info.Uses[x.Sel].(*types.Var); ok {
			return v
		}
	}
	return nil
}

// held is what an expression holds, as values to follow: a field read off a
// known literal gives that literal's value; otherwise every value the
// variable or field is given (all of them, or none when one is unknown).
// crossed: the value was given outside the expression's own function.
func (t *tableEval) held(e ast.Expr, info *types.Info, depth int) ([]valueAt, bool) {
	switch x := ast.Unparen(e).(type) {
	case *ast.SelectorExpr:
		if sel := info.Selections[x]; sel != nil && sel.Kind() == types.FieldVal {
			if lit, litInfo := t.literal(x.X, info, depth+1); lit != nil {
				st, ok := litInfo.TypeOf(lit).Underlying().(*types.Struct)
				if ok {
					for i, el := range lit.Elts {
						if kv, ok := el.(*ast.KeyValueExpr); ok {
							if id, ok := kv.Key.(*ast.Ident); ok && id.Name == x.Sel.Name {
								return []valueAt{{kv.Value, litInfo}}, true
							}
						} else if i < st.NumFields() && st.Field(i).Name() == x.Sel.Name {
							return []valueAt{{el, litInfo}}, true
						}
					}
				}
				return nil, false
			}
			vs := t.values(sel.Obj())
			// A field of a value not known: only the one value every
			// write gives it.
			if len(vs) != 1 {
				return nil, false
			}
			return vs, true
		}
		if obj := t.object(x, info); obj != nil {
			return t.values(obj), true
		}
	case *ast.Ident:
		if obj := t.object(x, info); obj != nil {
			v := obj.(*types.Var)
			return t.values(obj), v.Parent() == v.Pkg().Scope()
		}
	case *ast.CallExpr:
		if fn, ok := info.Uses[identOf(x.Fun)].(*types.Func); ok {
			if r, ok := t.funcs[t.pos(fn.Origin().Pos())]; ok {
				return []valueAt{r}, true
			}
		}
	}
	return nil, false
}

// table is the table names an expression gives a builder's table argument
// (nil when any is not known), and whether one came from outside the
// expression's own function.
func (t *tableEval) table(e ast.Expr, info *types.Info, depth int) ([]string, bool) {
	if depth > 10 {
		return nil, false
	}
	if tv, ok := info.Types[e]; ok && tv.Value != nil {
		if tv.Value.Kind() == constant.String {
			return []string{constant.StringVal(tv.Value)}, false
		}
		return nil, false
	}
	if call, ok := ast.Unparen(e).(*ast.CallExpr); ok {
		if fn, ok := info.Uses[identOf(call.Fun)].(*types.Func); ok && isQueryBuilder(fn.Pkg()) {
			sig := fn.Type().(*types.Signature)
			// goqu.T(name): a table; T(name).As(alias) is still it.
			if sig.Recv() == nil && fn.Name() == "T" && len(call.Args) == 1 {
				return t.table(call.Args[0], info, depth+1)
			}
			if sig.Recv() != nil && fn.Name() == "As" {
				if sel, ok := ast.Unparen(call.Fun).(*ast.SelectorExpr); ok {
					return t.table(sel.X, info, depth+1)
				}
			}
			return nil, false
		}
	}
	vs, crossed := t.held(e, info, depth)
	if len(vs) == 0 {
		return nil, false
	}
	var found []string
	for _, v := range vs {
		names, c := t.table(v.expr, v.info, depth+1)
		if names == nil {
			return nil, false
		}
		crossed = crossed || c
		found = append(found, names...)
	}
	return found, crossed
}

// tableCall is a builder method or function a chain calls with a table.
type tableCall struct {
	method   string
	declared string
	receiver *types.Named
	table    string
}

// chain is the table calls of the builder chain an expression continues
// (nil when one is not known), and whether part of it was built outside
// the expression's own function.
func (t *tableEval) chain(e ast.Expr, info *types.Info, depth int) ([]tableCall, bool) {
	if depth > 10 {
		return nil, false
	}
	if call, ok := ast.Unparen(e).(*ast.CallExpr); ok {
		if fn, ok := info.Uses[identOf(call.Fun)].(*types.Func); ok && isQueryBuilder(fn.Pkg()) {
			sig := fn.Type().(*types.Signature)
			var found []tableCall
			crossed := false
			if builderTableMethods[fn.Name()] && len(call.Args) > 0 {
				names, c := t.table(call.Args[0], info, depth+1)
				if names == nil {
					return nil, false
				}
				crossed = c
				var recv *types.Named
				if sig.Recv() != nil {
					recv, _ = types.Unalias(derefType(sig.Recv().Type())).(*types.Named)
				}
				for _, name := range names {
					found = append(found, tableCall{fn.Name(), fn.Pkg().Path(), recv, name})
				}
			}
			if sel, ok := ast.Unparen(call.Fun).(*ast.SelectorExpr); ok && sig.Recv() != nil {
				rest, c := t.chain(sel.X, info, depth+1)
				if rest == nil && len(found) == 0 {
					return nil, false
				}
				found = append(found, rest...)
				crossed = crossed || c
			}
			return found, crossed
		}
	}
	vs, crossed := t.held(e, info, depth)
	if len(vs) == 0 {
		return nil, false
	}
	var found []tableCall
	for _, v := range vs {
		calls, c := t.chain(v.expr, v.info, depth+1)
		if calls == nil {
			return nil, false
		}
		crossed = crossed || c
		found = append(found, calls...)
	}
	return found, crossed
}

func derefType(t types.Type) types.Type {
	if p, ok := t.(*types.Pointer); ok {
		return p.Elem()
	}
	return t
}

// heldTables emits a "builder_table" fact where a builder call's table, or
// the builder a call continues, is held outside the call's own function: a
// table argument that is a variable, field or function result naming a
// table (dialect.From(t) with t := s.table(), a field holding goqu.T(name)),
// and a builder kept in a variable or field and built elsewhere
// (s.postsQuery.Where(...) with s.postsQuery = sq.Select(...).From("Posts")
// in a constructor): the call is where the table is read or written.
func heldTables(units []*checkedPackage, emit func(fact), where func(token.Pos) (string, int, int), named func(types.Type) *namedType) {
	t := &tableEval{where: where, vars: map[string][]valueAt{}, funcs: map[string]valueAt{}, params: map[string]bool{}}
	t.index(units)
	seen := map[string]bool{}
	for _, c := range units {
		for _, file := range c.files {
			ast.Inspect(file, func(n ast.Node) bool {
				call, ok := n.(*ast.CallExpr)
				if !ok {
					return true
				}
				sel, ok := ast.Unparen(call.Fun).(*ast.SelectorExpr)
				if !ok {
					return true
				}
				fn, ok := c.info.Uses[sel.Sel].(*types.Func)
				if !ok || !isQueryBuilder(fn.Pkg()) {
					return true
				}
				sig := fn.Type().(*types.Signature)
				var calls []tableCall
				crossed := false
				if builderTableMethods[fn.Name()] && len(call.Args) > 0 {
					if tv, ok := c.info.Types[call.Args[0]]; ok && tv.Value != nil {
						return true
					}
					names, cr := t.table(call.Args[0], c.info, 0)
					if names == nil {
						return true
					}
					var recv *types.Named
					if sig.Recv() != nil {
						recv, _ = types.Unalias(derefType(sig.Recv().Type())).(*types.Named)
					}
					for _, name := range names {
						calls = append(calls, tableCall{fn.Name(), fn.Pkg().Path(), recv, name})
					}
					crossed = cr
				} else if sig.Recv() != nil {
					// The chain's start: a builder kept elsewhere.
					if inner, ok := ast.Unparen(sel.X).(*ast.CallExpr); ok {
						if f, ok := c.info.Uses[identOf(inner.Fun)].(*types.Func); ok && isQueryBuilder(f.Pkg()) {
							return true
						}
					}
					calls, crossed = t.chain(sel.X, c.info, 0)
				}
				if !crossed {
					return true
				}
				f, line, column := where(call.Pos())
				for _, tc := range calls {
					k := fmt.Sprintf("%s:%d:%d:%s:%s", f, line, column, tc.method, tc.table)
					if seen[k] {
						continue
					}
					seen[k] = true
					out := fact{
						Kind: "builder_table", File: f, Line: line, Column: column,
						Method: tc.method, Declared: tc.declared, Value: tc.table,
					}
					if tc.receiver != nil {
						out.Receiver = named(tc.receiver)
					}
					emit(out)
				}
				return true
			})
		}
	}
}

// argumentTypes emits an "argument_types" fact for each call in the files
// passing an argument whose static type is a module type with a
// constant_method: the named type of each argument (none where it has no
// such method, or is an interface). A callee taking an interface calls
// those methods on what each call passes.
func argumentTypes(files []*ast.File, info *types.Info, emit func(fact), where func(token.Pos) (string, int, int), named func(types.Type) *namedType, withMethods map[string]bool, seen map[string]bool) {
	if len(withMethods) == 0 {
		return
	}
	for _, file := range files {
		ast.Inspect(file, func(n ast.Node) bool {
			call, ok := n.(*ast.CallExpr)
			if !ok {
				return true
			}
			var found []*namedType
			typed := false
			for _, arg := range call.Args {
				var t *namedType
				if typ := info.TypeOf(arg); typ != nil && !types.IsInterface(typ) {
					if _, pointer := typ.(*types.Pointer); pointer {
						typ = typ.(*types.Pointer).Elem()
					}
					if _, ok := types.Unalias(typ).(*types.Named); ok {
						t = named(typ)
					}
				}
				if t != nil && withMethods[t.Package+"."+t.Name] {
					typed = true
				} else {
					t = nil
				}
				found = append(found, t)
			}
			if !typed {
				return true
			}
			f, line, column := where(call.Pos())
			key := fmt.Sprintf("%s:%d:%d", f, line, column)
			if f == "" || seen[key] {
				return true
			}
			seen[key] = true
			emit(fact{Kind: "argument_types", File: f, Line: line, Column: column, Types: found})
			return true
		})
	}
}

// constantMethods emits a "constant_method" fact for each method of the
// files with no parameters whose body is one return of a constant string.
func constantMethods(files []*ast.File, info *types.Info, emit func(fact), where func(token.Pos) (string, int, int), named func(types.Type) *namedType, seen map[string]bool, withMethods map[string]bool) {
	for _, file := range files {
		for _, decl := range file.Decls {
			fn, ok := decl.(*ast.FuncDecl)
			if !ok || fn.Recv == nil || fn.Body == nil || fn.Type.Params.NumFields() != 0 || len(fn.Body.List) != 1 {
				continue
			}
			ret, ok := fn.Body.List[0].(*ast.ReturnStmt)
			if !ok || len(ret.Results) != 1 {
				continue
			}
			value := info.Types[ret.Results[0]].Value
			if value == nil || value.Kind() != constant.String {
				continue
			}
			obj, ok := info.Defs[fn.Name].(*types.Func)
			if !ok {
				continue
			}
			t := named(obj.Type().(*types.Signature).Recv().Type())
			f, line, column := where(fn.Pos())
			if t == nil || f == "" {
				continue
			}
			withMethods[t.Package+"."+t.Name] = true
			key := fmt.Sprintf("%s:%d:%d", f, line, column)
			if seen[key] {
				continue
			}
			seen[key] = true
			emit(fact{Kind: "constant_method", File: f, Line: line, Column: column, Type: t, Method: fn.Name.Name, Table: constant.StringVal(value)})
		}
	}
}

// literalFactories gives, for each module function whose every return
// statement returns a func literal with a named first parameter, the
// reference of that parameter in the first one: a function building the
// callback a call is given (chi's r.Route("/x", routes(api)), where
// routes returns func(r chi.Router) {...}). Keyed as key keys them.
func literalFactories(sources []environmentSource, key func(*types.Func) string, where func(token.Pos) (string, int, int)) map[string]string {
	found := map[string]string{}
	for _, source := range sources {
		for _, file := range source.files {
			for _, decl := range file.Decls {
				declaration, ok := decl.(*ast.FuncDecl)
				if !ok || declaration.Body == nil {
					continue
				}
				fn, _ := source.info.Defs[declaration.Name].(*types.Func)
				k := key(fn)
				if k == "" {
					continue
				}
				parameter, every := "", true
				ast.Inspect(declaration.Body, func(node ast.Node) bool {
					if !every {
						return false
					}
					switch n := node.(type) {
					case *ast.FuncLit:
						// Its own returns are not the function's.
						return false
					case *ast.ReturnStmt:
						if len(n.Results) != 1 {
							every = false
							return false
						}
						literal, ok := ast.Unparen(n.Results[0]).(*ast.FuncLit)
						if !ok || literal.Type.Params == nil || len(literal.Type.Params.List) == 0 || len(literal.Type.Params.List[0].Names) == 0 {
							every = false
							return false
						}
						if parameter == "" {
							v, ok := source.info.Defs[literal.Type.Params.List[0].Names[0]].(*types.Var)
							if !ok {
								every = false
								return false
							}
							f, line, column := where(v.Pos())
							if f == "" {
								every = false
								return false
							}
							parameter = fmt.Sprintf("o:%s:%d:%d", f, line, column)
						}
					}
					return true
				})
				if every && parameter != "" {
					found[k] = parameter
				}
			}
		}
	}
	return found
}

// environmentLookups are the standard library functions that read one
// environment variable by name.
var environmentLookups = map[string]bool{
	"os.Getenv":      true,
	"os.LookupEnv":   true,
	"syscall.Getenv": true,
}

// environmentHelper is a module function that passes one of its
// parameters, unchanged, to an environment lookup, directly or through
// another helper: a call of it reads the variable its argument names.
type environmentHelper struct {
	index    int    // the parameter
	declared string // the lookup's package ("os")
	method   string // and name ("Getenv")
	// Whether the helper's first result is the string it reads, and the
	// parameter it returns as it is (the text used when the variable is
	// unset: getEnv(name, fallback)), -1 for none (see helperResults).
	returns  bool
	fallback int
}

// environmentTables finds the tables the module matches the whole
// environment against: os.Environ() handed (directly or through parameters
// of the module's functions) to a loop over its entries, each entry cut at
// its "=" (strings.Cut, strings.SplitN and the like) and the name used as
// the key of a map variable or field (cp.options[key]). Every string
// constant the module indexes that same map with, and every key of a map
// literal written to it, names an environment variable the code reads
// there: each is emitted as a "call" fact of os.Environ with that name.
func environmentTables(sources []environmentSource, where func(token.Pos) (string, int, int), emit func(fact)) {
	const (
		entries = iota // the list os.Environ() returns
		entry          // one "NAME=value" entry
		parts          // an entry split into its name and value
		name           // the entry's name
	)
	type flow struct {
		decl *ast.FuncDecl
		info *types.Info
		v    *types.Var
		role int
	}
	decls := map[*types.Func]flow{}
	for _, s := range sources {
		for _, f := range s.files {
			for _, d := range f.Decls {
				if fd, ok := d.(*ast.FuncDecl); ok && fd.Body != nil {
					if fn, ok := s.info.Defs[fd.Name].(*types.Func); ok {
						decls[fn] = flow{decl: fd, info: s.info}
					}
				}
			}
		}
	}
	callee := func(info *types.Info, call *ast.CallExpr) *types.Func {
		switch x := ast.Unparen(call.Fun).(type) {
		case *ast.Ident:
			fn, _ := info.Uses[x].(*types.Func)
			return fn
		case *ast.SelectorExpr:
			fn, _ := info.Uses[x.Sel].(*types.Func)
			return fn
		}
		return nil
	}
	isEnviron := func(info *types.Info, e ast.Expr) bool {
		call, ok := ast.Unparen(e).(*ast.CallExpr)
		if !ok || len(call.Args) != 0 {
			return false
		}
		fn := callee(info, call)
		return fn != nil && fn.Pkg() != nil && fn.Pkg().Path() == "os" && fn.Name() == "Environ"
	}
	variable := func(info *types.Info, e ast.Expr) *types.Var {
		if id, ok := ast.Unparen(e).(*ast.Ident); ok {
			if v, ok := info.Uses[id].(*types.Var); ok {
				return v
			}
			if v, ok := info.Defs[id].(*types.Var); ok {
				return v
			}
		}
		return nil
	}
	parameter := func(fn *types.Func, index int) (flow, bool) {
		target, ok := decls[fn]
		if !ok {
			return flow{}, false
		}
		params := fn.Type().(*types.Signature).Params()
		if index >= params.Len() || (fn.Type().(*types.Signature).Variadic() && index >= params.Len()-1) {
			return flow{}, false
		}
		target.v = params.At(index)
		return target, true
	}
	seen := map[*types.Var]bool{}
	var work []flow
	push := func(f flow) {
		if f.v != nil && !seen[f.v] {
			seen[f.v] = true
			work = append(work, f)
		}
	}
	// handed follows a value given to a call of the module's function into
	// the parameter at its position.
	handed := func(info *types.Info, call *ast.CallExpr, matches func(ast.Expr) bool, role int) {
		fn := callee(info, call)
		if fn == nil {
			return
		}
		for i, arg := range call.Args {
			if matches(arg) {
				if target, ok := parameter(fn, i); ok {
					target.role = role
					push(target)
				}
			}
		}
	}
	for _, s := range sources {
		for _, f := range s.files {
			for _, d := range f.Decls {
				fd, ok := d.(*ast.FuncDecl)
				if !ok || fd.Body == nil {
					continue
				}
				ast.Inspect(fd.Body, func(n ast.Node) bool {
					switch x := n.(type) {
					case *ast.CallExpr:
						handed(s.info, x, func(e ast.Expr) bool { return isEnviron(s.info, e) }, entries)
					case *ast.AssignStmt:
						if len(x.Lhs) == 1 && len(x.Rhs) == 1 && isEnviron(s.info, x.Rhs[0]) {
							push(flow{fd, s.info, variable(s.info, x.Lhs[0]), entries})
						}
					case *ast.RangeStmt:
						if x.Value != nil && isEnviron(s.info, x.X) {
							push(flow{fd, s.info, variable(s.info, x.Value), entry})
						}
					}
					return true
				})
			}
		}
	}
	tables := map[types.Object]bool{}
	tableOf := func(info *types.Info, e ast.Expr) types.Object {
		t := info.TypeOf(e)
		if t == nil {
			return nil
		}
		if _, ok := t.Underlying().(*types.Map); !ok {
			return nil
		}
		switch x := ast.Unparen(e).(type) {
		case *ast.Ident:
			return info.Uses[x]
		case *ast.SelectorExpr:
			return info.Uses[x.Sel]
		}
		return nil
	}
	for len(work) > 0 {
		current := work[0]
		work = work[1:]
		info := current.info
		is := func(e ast.Expr) bool { return variable(info, e) == current.v }
		// The name an expression gives: the variable itself, or the first
		// part of a split entry (parts[0]).
		named := func(e ast.Expr) bool {
			if current.role == name {
				return is(e)
			}
			if index, ok := ast.Unparen(e).(*ast.IndexExpr); ok && current.role == parts && is(index.X) {
				if tv, ok := info.Types[index.Index]; ok && tv.Value != nil && tv.Value.String() == "0" {
					return true
				}
			}
			return false
		}
		ast.Inspect(current.decl.Body, func(n ast.Node) bool {
			switch x := n.(type) {
			case *ast.RangeStmt:
				if current.role == entries && x.Value != nil && is(x.X) {
					push(flow{current.decl, info, variable(info, x.Value), entry})
				}
			case *ast.AssignStmt:
				if current.role == entry && len(x.Rhs) == 1 {
					if call, ok := x.Rhs[0].(*ast.CallExpr); ok && len(x.Lhs) >= 1 && cutsAtEquals(info, call) {
						for _, arg := range call.Args {
							if is(arg) {
								role := name
								if _, ok := info.TypeOf(x.Lhs[0]).(*types.Slice); ok {
									role = parts
								}
								push(flow{current.decl, info, variable(info, x.Lhs[0]), role})
								break
							}
						}
					}
				}
				if current.role == parts && len(x.Lhs) == 1 && len(x.Rhs) == 1 && named(x.Rhs[0]) {
					push(flow{current.decl, info, variable(info, x.Lhs[0]), name})
				}
			case *ast.IndexExpr:
				if (current.role == name || current.role == parts) && named(x.Index) {
					if obj := tableOf(info, x.X); obj != nil {
						tables[obj] = true
					}
				}
			case *ast.CallExpr:
				switch current.role {
				case entries:
					handed(info, x, is, entries)
				case entry:
					handed(info, x, is, entry)
				case parts, name:
					handed(info, x, named, name)
				}
			}
			return true
		})
	}
	if len(tables) == 0 {
		return
	}
	read := func(info *types.Info, key ast.Expr) {
		tv, ok := info.Types[key]
		if !ok || tv.Value == nil || tv.Value.Kind() != constant.String {
			return
		}
		f, line, column := where(key.Pos())
		emit(fact{
			Kind: "call", File: f, Line: line, Column: column,
			Method: "Environ", Declared: "os",
			Arguments: []argument{{Texts: []string{constant.StringVal(tv.Value)}}},
		})
	}
	for _, s := range sources {
		for _, f := range s.files {
			ast.Inspect(f, func(n ast.Node) bool {
				switch x := n.(type) {
				case *ast.IndexExpr:
					if obj := tableOf(s.info, x.X); obj != nil && tables[obj] {
						read(s.info, x.Index)
					}
				case *ast.KeyValueExpr:
					// A map literal written to a table field (options:
					// map[string]*option{"LOG_FILE": ...}).
					if id, ok := x.Key.(*ast.Ident); ok && tables[s.info.Uses[id]] {
						if literal, ok := ast.Unparen(x.Value).(*ast.CompositeLit); ok {
							for _, element := range literal.Elts {
								if kv, ok := element.(*ast.KeyValueExpr); ok {
									read(s.info, kv.Key)
								}
							}
						}
					}
				case *ast.ValueSpec:
					// A map literal a table is declared with (var t =
					// map[...]...{...}).
					for i, id := range x.Names {
						if i >= len(x.Values) || !tables[s.info.Defs[id]] {
							continue
						}
						if literal, ok := ast.Unparen(x.Values[i]).(*ast.CompositeLit); ok {
							for _, element := range literal.Elts {
								if kv, ok := element.(*ast.KeyValueExpr); ok {
									read(s.info, kv.Key)
								}
							}
						}
					}
				case *ast.AssignStmt:
					// A map literal assigned to a table (t = map[...]...{...}).
					for i, left := range x.Lhs {
						if i >= len(x.Rhs) {
							break
						}
						if obj := tableOf(s.info, left); obj == nil || !tables[obj] {
							continue
						}
						if literal, ok := ast.Unparen(x.Rhs[i]).(*ast.CompositeLit); ok {
							for _, element := range literal.Elts {
								if kv, ok := element.(*ast.KeyValueExpr); ok {
									read(s.info, kv.Key)
								}
							}
						}
					}
				}
				return true
			})
		}
	}
}

// cutsAtEquals reports whether a call is given the string constant "=" (an
// environment entry cut at its first "=": strings.Cut(entry, "="),
// strings.SplitN(entry, "=", 2)), so that its first result is the whole name.
func cutsAtEquals(info *types.Info, call *ast.CallExpr) bool {
	for _, arg := range call.Args {
		if tv, ok := info.Types[arg]; ok && tv.Value != nil && tv.Value.Kind() == constant.String && constant.StringVal(tv.Value) == "=" {
			return true
		}
	}
	return false
}

type environmentSource struct {
	files []*ast.File
	info  *types.Info
}

// environmentHelpers finds the module's environment helpers by their
// function reference (key), following helpers that call helpers until no
// more are found. A parameter the function writes, or whose address it
// takes, is not passed on unchanged; a variadic one is not one name.
func environmentHelpers(sources []environmentSource, key func(*types.Func) string) map[string]environmentHelper {
	helpers := map[string]environmentHelper{}
	callee := func(info *types.Info, call *ast.CallExpr) *types.Func {
		var obj types.Object
		switch x := ast.Unparen(call.Fun).(type) {
		case *ast.Ident:
			obj = info.Uses[x]
		case *ast.SelectorExpr:
			if selection := info.Selections[x]; selection != nil {
				obj = selection.Obj()
			} else {
				obj = info.Uses[x.Sel]
			}
		}
		fn, _ := obj.(*types.Func)
		return fn
	}
	for changed := true; changed; {
		changed = false
		for _, source := range sources {
			info := source.info
			for _, file := range source.files {
				for _, decl := range file.Decls {
					declaration, ok := decl.(*ast.FuncDecl)
					if !ok || declaration.Body == nil {
						continue
					}
					fn, _ := info.Defs[declaration.Name].(*types.Func)
					k := key(fn)
					if k == "" {
						continue
					}
					if _, ok := helpers[k]; ok {
						continue
					}
					signature := fn.Type().(*types.Signature)
					params := map[*types.Var]int{}
					for i := 0; i < signature.Params().Len(); i++ {
						if signature.Variadic() && i == signature.Params().Len()-1 {
							continue
						}
						params[signature.Params().At(i)] = i
					}
					written := map[*types.Var]bool{}
					found := map[*types.Var]environmentHelper{}
					use := func(e ast.Expr) *types.Var {
						id, ok := ast.Unparen(e).(*ast.Ident)
						if !ok {
							return nil
						}
						v, _ := info.Uses[id].(*types.Var)
						return v
					}
					ast.Inspect(declaration.Body, func(node ast.Node) bool {
						switch n := node.(type) {
						case *ast.AssignStmt:
							for _, left := range n.Lhs {
								if v := use(left); v != nil {
									written[v] = true
								}
							}
						case *ast.IncDecStmt:
							if v := use(n.X); v != nil {
								written[v] = true
							}
						case *ast.UnaryExpr:
							if n.Op == token.AND {
								if v := use(n.X); v != nil {
									written[v] = true
								}
							}
						case *ast.CallExpr:
							target := callee(info, n)
							if target == nil {
								return true
							}
							h, ok := helpers[key(target)]
							if pkg := target.Pkg(); !ok && pkg != nil && environmentLookups[pkg.Path()+"."+target.Name()] {
								h, ok = environmentHelper{index: 0, declared: pkg.Path(), method: target.Name(), fallback: -1}, true
							}
							if !ok || h.index >= len(n.Args) {
								return true
							}
							if v := use(n.Args[h.index]); v != nil {
								if i, ok := params[v]; ok {
									found[v] = environmentHelper{index: i, declared: h.declared, method: h.method, fallback: -1}
								}
							}
						}
						return true
					})
					best := -1
					for v, h := range found {
						if !written[v] && (best < 0 || h.index < helpers[k].index) {
							helpers[k], best = h, h.index
							changed = true
						}
					}
				}
			}
		}
	}
	return helpers
}

// helperResults sets, for each environment helper whose first result is a
// string, returns, and the parameter it returns unchanged (written
// nowhere in its body) as fallback, when there is exactly one.
func helperResults(sources []environmentSource, key func(*types.Func) string, helpers map[string]environmentHelper) {
	for _, source := range sources {
		info := source.info
		for _, file := range source.files {
			for _, decl := range file.Decls {
				declaration, ok := decl.(*ast.FuncDecl)
				if !ok || declaration.Body == nil {
					continue
				}
				fn, _ := info.Defs[declaration.Name].(*types.Func)
				k := key(fn)
				h, ok := helpers[k]
				if !ok || k == "" {
					continue
				}
				h.fallback = -1
				signature := fn.Type().(*types.Signature)
				if signature.Results().Len() >= 1 {
					if b, ok := signature.Results().At(0).Type().Underlying().(*types.Basic); ok && b.Kind() == types.String {
						h.returns = true
					}
				}
				params := map[*types.Var]int{}
				for i := 0; i < signature.Params().Len(); i++ {
					params[signature.Params().At(i)] = i
				}
				written := map[*types.Var]bool{}
				returned := map[int]bool{}
				ast.Inspect(declaration.Body, func(node ast.Node) bool {
					switch n := node.(type) {
					case *ast.FuncLit:
						return false
					case *ast.AssignStmt:
						for _, left := range n.Lhs {
							if id, ok := ast.Unparen(left).(*ast.Ident); ok {
								if v, ok := info.Uses[id].(*types.Var); ok {
									written[v] = true
								}
							}
						}
					case *ast.ReturnStmt:
						if len(n.Results) >= 1 {
							if id, ok := ast.Unparen(n.Results[0]).(*ast.Ident); ok {
								if v, ok := info.Uses[id].(*types.Var); ok {
									if i, ok := params[v]; ok && i != h.index {
										returned[i] = true
									}
								}
							}
						}
					}
					return true
				})
				for i := range returned {
					if written[signature.Params().At(i)] {
						delete(returned, i)
					}
				}
				if len(returned) == 1 {
					for i := range returned {
						h.fallback = i
					}
				}
				helpers[k] = h
			}
		}
	}
}

// helperValue is the variable a call of an environment helper that
// returns its value reads, with a constant name, and the constant text it
// gives as the helper's fallback (getEnv("TOPIC", "orders")).
func helperValue(info *types.Info, call *ast.CallExpr, helpers map[string]environmentHelper, ref string) (fieldValue, bool) {
	h, ok := helpers[ref]
	if !ok || ref == "" || !h.returns || h.index >= len(call.Args) {
		return fieldValue{}, false
	}
	text := func(e ast.Expr) *string {
		if c := info.Types[e].Value; c != nil && c.Kind() == constant.String {
			s := constant.StringVal(c)
			return &s
		}
		return nil
	}
	name := text(call.Args[h.index])
	if name == nil || *name == "" {
		return fieldValue{}, false
	}
	v := fieldValue{env: *name}
	if h.fallback >= 0 && h.fallback < len(call.Args) {
		v.fallback = text(call.Args[h.fallback])
	}
	return v, true
}

// fieldValue is what a struct field holds: an environment variable's
// value (env, with the text used when it is unset, nil for none), or a
// constant text.
type fieldValue struct {
	env      string
	fallback *string
	text     *string
	// A []string literal of constant strings: its elements.
	items []string
	// A chain of struct fields through a configuration type (configPath):
	// the value's key path from the document's root.
	config string
	// A parameter of the module's function (by function reference) and
	// its index: a field a constructor sets from what it is given.
	function string
	index    int
}

// writtenFields are the struct fields the module's non-test code writes in
// exactly one place, with a value known there, by "o:file:line:column" of
// the field: a key of a composite literal or an assignment's target, given
// a constant string, a chain of fields through a configuration type
// (configPath), a standard library lookup with a constant name, a
// call of an environment helper that returns the value (helperValue), or
// of a function without parameters returning one (environmentDefaults). A
// field written elsewhere, given positionally, whose address is taken, or
// of a struct type the repository decodes configuration into, is not one.
func writtenFields(sources []environmentSource, key func(*types.Func) string, helpers map[string]environmentHelper, defaults map[string]environmentDefault, where func(token.Pos) (string, int, int)) map[string]fieldValue {
	ref := func(v *types.Var) string {
		f, line, column := where(v.Pos())
		if f == "" {
			return ""
		}
		return fmt.Sprintf("o:%s:%d:%d", f, line, column)
	}
	writes := map[string]int{}
	known := map[string]fieldValue{}
	for _, source := range sources {
		info := source.info
		// The parameters of the module's functions that their bodies do
		// not write, by object: (function reference, index).
		type parameter struct {
			function string
			index    int
		}
		parameters := map[*types.Var]parameter{}
		for _, file := range source.files {
			for _, decl := range file.Decls {
				declaration, ok := decl.(*ast.FuncDecl)
				if !ok || declaration.Body == nil {
					continue
				}
				fn, _ := info.Defs[declaration.Name].(*types.Func)
				k := key(fn)
				if k == "" {
					continue
				}
				signature := fn.Type().(*types.Signature)
				own := map[*types.Var]parameter{}
				for i := 0; i < signature.Params().Len(); i++ {
					if signature.Variadic() && i == signature.Params().Len()-1 {
						continue
					}
					own[signature.Params().At(i)] = parameter{k, i}
				}
				ast.Inspect(declaration.Body, func(node ast.Node) bool {
					switch n := node.(type) {
					case *ast.AssignStmt:
						for _, left := range n.Lhs {
							if id, ok := ast.Unparen(left).(*ast.Ident); ok {
								if v, ok := info.Uses[id].(*types.Var); ok {
									delete(own, v)
								}
							}
						}
					case *ast.UnaryExpr:
						if n.Op == token.AND {
							if id, ok := ast.Unparen(n.X).(*ast.Ident); ok {
								if v, ok := info.Uses[id].(*types.Var); ok {
									delete(own, v)
								}
							}
						}
					}
					return true
				})
				for v, p := range own {
					parameters[v] = p
				}
			}
		}
		value := func(e ast.Expr) (fieldValue, bool) {
			if id, ok := ast.Unparen(e).(*ast.Ident); ok {
				if v, ok := info.Uses[id].(*types.Var); ok {
					if p, ok := parameters[v]; ok {
						if b, ok := v.Type().Underlying().(*types.Basic); ok && b.Info()&types.IsString != 0 {
							return fieldValue{function: p.function, index: p.index}, true
						}
						if s, ok := v.Type().Underlying().(*types.Slice); ok {
							if b, ok := s.Elem().Underlying().(*types.Basic); ok && b.Info()&types.IsString != 0 {
								return fieldValue{function: p.function, index: p.index}, true
							}
						}
					}
				}
			}
			if c := info.Types[e].Value; c != nil && c.Kind() == constant.String {
				s := constant.StringVal(c)
				return fieldValue{text: &s}, true
			}
			if items, ok := constantStrings(e, info); ok {
				return fieldValue{items: items}, true
			}
			if path := configPath(e, info); path != "" {
				return fieldValue{config: path}, true
			}
			call, ok := ast.Unparen(e).(*ast.CallExpr)
			if !ok {
				return fieldValue{}, false
			}
			fn := calleeFunc(call, info)
			if fn == nil {
				return fieldValue{}, false
			}
			if fn.Pkg() != nil && environmentLookups[fn.Pkg().Path()+"."+fn.Name()] && len(call.Args) == 1 {
				if c := info.Types[call.Args[0]].Value; c != nil && c.Kind() == constant.String {
					return fieldValue{env: constant.StringVal(c)}, true
				}
				return fieldValue{}, false
			}
			if v, ok := helperValue(info, call, helpers, key(fn)); ok {
				return v, true
			}
			if d, ok := defaults[key(fn)]; ok && len(call.Args) == 0 {
				if d.name == "" {
					return fieldValue{text: d.fallback}, d.fallback != nil
				}
				return fieldValue{env: d.name, fallback: d.fallback}, true
			}
			return fieldValue{}, false
		}
		write := func(v *types.Var, e ast.Expr) {
			r := ref(v)
			if r == "" {
				return
			}
			writes[r]++
			if e == nil {
				writes[r]++ // not known: never one
				return
			}
			if found, ok := value(e); ok {
				known[r] = found
			} else {
				writes[r]++
			}
		}
		field := func(e ast.Expr) *types.Var {
			sel, ok := ast.Unparen(e).(*ast.SelectorExpr)
			if !ok {
				return nil
			}
			s := info.Selections[sel]
			if s == nil || s.Kind() != types.FieldVal {
				return nil
			}
			v, _ := s.Obj().(*types.Var)
			return v
		}
		for _, file := range source.files {
			name, _, _ := where(file.Pos())
			if strings.HasSuffix(name, "_test.go") {
				continue
			}
			ast.Inspect(file, func(node ast.Node) bool {
				switch n := node.(type) {
				case *ast.CompositeLit:
					t := info.TypeOf(n)
					if t == nil {
						return true
					}
					st, ok := t.Underlying().(*types.Struct)
					if !ok {
						return true
					}
					decoded := decodedConfig[typeKey(t)] || configTypes[typeKey(t)] != nil || envTypes[typeKey(t)] != nil
					for i, element := range n.Elts {
						if kv, ok := element.(*ast.KeyValueExpr); ok {
							if id, ok := kv.Key.(*ast.Ident); ok {
								if v, ok := info.Uses[id].(*types.Var); ok && v.IsField() {
									if decoded {
										write(v, nil)
									} else {
										write(v, kv.Value)
									}
								}
							}
						} else if i < st.NumFields() {
							// An unkeyed literal lists every field in order.
							if decoded {
								write(st.Field(i), nil)
							} else {
								write(st.Field(i), element)
							}
						}
					}
				case *ast.AssignStmt:
					for i, left := range n.Lhs {
						v := field(left)
						if v == nil {
							continue
						}
						if n.Tok == token.ASSIGN && len(n.Lhs) == len(n.Rhs) {
							write(v, n.Rhs[i])
						} else {
							write(v, nil)
						}
					}
				case *ast.IncDecStmt:
					if v := field(n.X); v != nil {
						write(v, nil)
					}
				case *ast.UnaryExpr:
					if n.Op == token.AND {
						if v := field(n.X); v != nil {
							write(v, nil)
						}
					}
				}
				return true
			})
		}
	}
	found := map[string]fieldValue{}
	for r, n := range writes {
		if v, ok := known[r]; ok && n == 1 {
			found[r] = v
		}
	}
	return found
}

// environmentDefault is what a value read from the environment is: the
// variable's name and the text used when the variable is unset or empty
// (nil when the code gives none).
type environmentDefault struct {
	name     string
	fallback *string
}

// environmentDefaults finds the module's functions without parameters that
// return a string read from the environment, else a fixed text
// (func topic() string { if t := os.Getenv("TOPIC"); t != "" { return t };
// return "orders" }), keyed by their function reference (key), and the
// package variables such a call initializes that nothing assigns again,
// keyed "o:file:line:column". Every return statement must return either a
// constant string or one variable's lookup: a direct call of a standard
// library lookup with a constant name, or a local that such a call defines
// and nothing writes again. At most one constant may be returned.
func environmentDefaults(sources []environmentSource, key func(*types.Func) string, where func(token.Pos) (string, int, int)) map[string]environmentDefault {
	found := map[string]environmentDefault{}
	lookup := func(info *types.Info, e ast.Expr) (string, bool) {
		call, ok := ast.Unparen(e).(*ast.CallExpr)
		if !ok || len(call.Args) != 1 {
			return "", false
		}
		sel, ok := call.Fun.(*ast.SelectorExpr)
		if !ok {
			return "", false
		}
		fn, ok := info.Uses[sel.Sel].(*types.Func)
		if !ok || fn.Pkg() == nil || !environmentLookups[fn.Pkg().Path()+"."+fn.Name()] {
			return "", false
		}
		c := info.Types[call.Args[0]].Value
		if c == nil || c.Kind() != constant.String {
			return "", false
		}
		return constant.StringVal(c), true
	}
	for _, source := range sources {
		info := source.info
		for _, file := range source.files {
			for _, decl := range file.Decls {
				declaration, ok := decl.(*ast.FuncDecl)
				if !ok || declaration.Body == nil || declaration.Recv != nil {
					continue
				}
				fn, _ := info.Defs[declaration.Name].(*types.Func)
				k := key(fn)
				if k == "" {
					continue
				}
				signature := fn.Type().(*types.Signature)
				if signature.Params().Len() != 0 || signature.Results().Len() != 1 {
					continue
				}
				if b, ok := signature.Results().At(0).Type().Underlying().(*types.Basic); !ok || b.Kind() != types.String {
					continue
				}
				// Locals a lookup defines, and locals written anywhere else.
				defined, written := map[*types.Var]string{}, map[*types.Var]bool{}
				ast.Inspect(declaration.Body, func(node ast.Node) bool {
					switch n := node.(type) {
					case *ast.AssignStmt:
						if n.Tok == token.DEFINE && len(n.Rhs) == 1 && len(n.Lhs) >= 1 {
							if name, ok := lookup(info, n.Rhs[0]); ok {
								if id, ok := n.Lhs[0].(*ast.Ident); ok {
									if v, ok := info.Defs[id].(*types.Var); ok {
										defined[v] = name
										return true
									}
								}
							}
						}
						for _, left := range n.Lhs {
							if id, ok := ast.Unparen(left).(*ast.Ident); ok {
								if v, ok := info.Uses[id].(*types.Var); ok {
									written[v] = true
								}
							}
						}
					case *ast.UnaryExpr:
						if n.Op == token.AND {
							if id, ok := ast.Unparen(n.X).(*ast.Ident); ok {
								if v, ok := info.Uses[id].(*types.Var); ok {
									written[v] = true
								}
							}
						}
					}
					return true
				})
				name, fallback, every := "", (*string)(nil), true
				ast.Inspect(declaration.Body, func(node ast.Node) bool {
					if !every {
						return false
					}
					switch n := node.(type) {
					case *ast.FuncLit:
						return false
					case *ast.ReturnStmt:
						if len(n.Results) != 1 {
							every = false
							return false
						}
						result := ast.Unparen(n.Results[0])
						read, ok := lookup(info, result)
						if !ok {
							if id, isIdent := result.(*ast.Ident); isIdent {
								if v, isVar := info.Uses[id].(*types.Var); isVar && !written[v] {
									read, ok = defined[v]
								}
							}
						}
						if ok {
							if name != "" && name != read {
								every = false
							}
							name = read
							return false
						}
						if c := info.Types[result].Value; c != nil && c.Kind() == constant.String {
							text := constant.StringVal(c)
							if fallback != nil && *fallback != text {
								every = false
							}
							fallback = &text
							return false
						}
						every = false
						return false
					}
					return true
				})
				if every && name != "" {
					found[k] = environmentDefault{name, fallback}
				}
			}
		}
	}
	// Package variables initialized by a call of one of those functions.
	reference := func(v *types.Var) string {
		f, line, column := where(v.Pos())
		if f == "" {
			return ""
		}
		return fmt.Sprintf("o:%s:%d:%d", f, line, column)
	}
	variables := map[string]environmentDefault{}
	for _, source := range sources {
		info := source.info
		for _, file := range source.files {
			for _, decl := range file.Decls {
				gen, ok := decl.(*ast.GenDecl)
				if !ok || gen.Tok != token.VAR {
					continue
				}
				for _, spec := range gen.Specs {
					vs := spec.(*ast.ValueSpec)
					if len(vs.Values) != len(vs.Names) {
						continue
					}
					for i, id := range vs.Names {
						call, ok := ast.Unparen(vs.Values[i]).(*ast.CallExpr)
						if !ok || len(call.Args) != 0 {
							continue
						}
						var fn *types.Func
						switch x := ast.Unparen(call.Fun).(type) {
						case *ast.Ident:
							fn, _ = info.Uses[x].(*types.Func)
						case *ast.SelectorExpr:
							fn, _ = info.Uses[x.Sel].(*types.Func)
						}
						d, ok := found[key(fn)]
						v, isVar := info.Defs[id].(*types.Var)
						if !ok || !isVar {
							continue
						}
						if r := reference(v); r != "" {
							variables[r] = d
						}
					}
				}
			}
		}
	}
	// A package variable written anywhere in the module (an assignment,
	// or its address taken) holds what that writes too.
	for _, source := range sources {
		info := source.info
		for _, file := range source.files {
			drop := func(e ast.Expr) {
				var obj types.Object
				switch x := ast.Unparen(e).(type) {
				case *ast.Ident:
					obj = info.Uses[x]
				case *ast.SelectorExpr:
					obj = info.Uses[x.Sel]
				}
				if v, ok := obj.(*types.Var); ok {
					delete(variables, reference(v))
				}
			}
			ast.Inspect(file, func(node ast.Node) bool {
				switch n := node.(type) {
				case *ast.AssignStmt:
					for _, left := range n.Lhs {
						drop(left)
					}
				case *ast.UnaryExpr:
					if n.Op == token.AND {
						drop(n.X)
					}
				}
				return true
			})
		}
	}
	for k, d := range variables {
		found[k] = d
	}
	return found
}

// netHTTP reports whether t is net/http's *Request or ResponseWriter, what
// a net/http handler passes on to the functions that read the request body
// or write the response.
func netHTTP(t types.Type) bool {
	if p, ok := t.(*types.Pointer); ok {
		t = p.Elem()
	}
	n, ok := types.Unalias(t).(*types.Named)
	if !ok || n.Obj().Pkg() == nil || n.Obj().Pkg().Path() != "net/http" {
		return false
	}
	return n.Obj().Name() == "Request" || n.Obj().Name() == "ResponseWriter"
}

// namedIn is the named types a parameter or result type is built from:
// through pointers, slices, arrays, maps, channels, variadic parameters and
// the type arguments of generic types (grpc.ServerStreamingClient[Feature]),
// not into struct fields or function types.
// mapValue is the named type of a map's values (through pointers to the
// map and to its values), or nil.
// How many map literals deep mapEntries reads nested map literals.
const maxMapDepth = 4

// An entry of a map literal keyed by constant strings: its key, the named
// type of its value (through pointers, slices and arrays), whether that
// value's static type is an interface, and the entries of a value that is
// itself such a map literal; the file, line and column of its key, and the
// line and column where its literal starts (columns 1-based bytes).
type mapEntry struct {
	Key       string     `json:"key"`
	Type      *namedType `json:"type,omitempty"`
	Interface bool       `json:"interface,omitempty"`
	Entries   []mapEntry `json:"entries,omitempty"`
	File      string     `json:"file,omitempty"`
	Line      int        `json:"line,omitempty"`
	Column    int        `json:"column,omitempty"`
	At        [2]int     `json:"at"`
}

// The entries of a map literal keyed by constant strings that an
// expression is (also through & and parentheses), up to depth maps deep;
// nil for anything else, or when a key is not a constant string.
func mapEntries(expr ast.Expr, info *types.Info, named func(types.Type) *namedType, where func(token.Pos) (string, int, int), depth int) []mapEntry {
	for {
		switch e := expr.(type) {
		case *ast.ParenExpr:
			expr = e.X
			continue
		case *ast.UnaryExpr:
			if e.Op == token.AND {
				expr = e.X
				continue
			}
		}
		break
	}
	literal, ok := expr.(*ast.CompositeLit)
	if !ok || depth <= 0 {
		return nil
	}
	t := info.TypeOf(literal)
	if t == nil {
		return nil
	}
	m, ok := t.Underlying().(*types.Map)
	if !ok {
		return nil
	}
	if key, ok := m.Key().Underlying().(*types.Basic); !ok || key.Info()&types.IsString == 0 {
		return nil
	}
	var found []mapEntry
	for _, element := range literal.Elts {
		pair, ok := element.(*ast.KeyValueExpr)
		if !ok {
			return nil
		}
		value := info.Types[pair.Key].Value
		if value == nil || value.Kind() != constant.String {
			return nil
		}
		entry := mapEntry{Key: constant.StringVal(value)}
		entry.File, entry.Line, entry.Column = where(pair.Key.Pos())
		_, entry.At[0], entry.At[1] = where(literal.Pos())
		entry.Entries = mapEntries(pair.Value, info, named, where, depth-1)
		if entry.Entries == nil {
			if vt := info.TypeOf(pair.Value); vt != nil {
				entry.Type = named(vt)
				entry.Interface = types.IsInterface(vt)
			}
		}
		found = append(found, entry)
	}
	return found
}

func mapValue(t types.Type, named func(types.Type) *namedType) *namedType {
	if t == nil {
		return nil
	}
	if p, ok := types.Unalias(t).(*types.Pointer); ok {
		t = p.Elem()
	}
	if m, ok := t.Underlying().(*types.Map); ok {
		return named(m.Elem())
	}
	return nil
}

func namedIn(t types.Type, named func(types.Type) *namedType) []*namedType {
	switch u := types.Unalias(t).(type) {
	case *types.Pointer:
		return namedIn(u.Elem(), named)
	case *types.Slice:
		return namedIn(u.Elem(), named)
	case *types.Array:
		return namedIn(u.Elem(), named)
	case *types.Chan:
		return namedIn(u.Elem(), named)
	case *types.Map:
		return append(namedIn(u.Key(), named), namedIn(u.Elem(), named)...)
	}
	n := named(t)
	if n == nil {
		return nil
	}
	found := []*namedType{n}
	if generic, ok := types.Unalias(t).(*types.Named); ok {
		for i := 0; i < generic.TypeArgs().Len(); i++ {
			found = append(found, namedIn(generic.TypeArgs().At(i), named)...)
		}
	}
	return found
}

// protoMessage reports whether t is a protobuf message type: its pointer
// has the ProtoReflect method that protoc-gen-go generates for every
// message (google.golang.org/protobuf/reflect/protoreflect.ProtoMessage).
func protoMessage(t types.Type) bool {
	n, ok := types.Unalias(t).(*types.Named)
	if !ok {
		return false
	}
	obj, _, _ := types.LookupFieldOrMethod(types.NewPointer(n), true, n.Obj().Pkg(), "ProtoReflect")
	method, ok := obj.(*types.Func)
	return ok && method.Type().(*types.Signature).Params().Len() == 0
}

// messagesIn is the protobuf message types a type is built from, as namedIn
// walks it.
func messagesIn(t types.Type, named func(types.Type) *namedType) []*namedType {
	found := []*namedType{}
	var walk func(types.Type)
	walk = func(t types.Type) {
		switch u := types.Unalias(t).(type) {
		case *types.Pointer:
			walk(u.Elem())
			return
		case *types.Slice:
			walk(u.Elem())
			return
		case *types.Array:
			walk(u.Elem())
			return
		case *types.Chan:
			walk(u.Elem())
			return
		case *types.Map:
			walk(u.Key())
			walk(u.Elem())
			return
		case *types.Named:
			if protoMessage(u) {
				if n := named(u); n != nil {
					found = append(found, n)
				}
			}
			for i := 0; i < u.TypeArgs().Len(); i++ {
				walk(u.TypeArgs().At(i))
			}
		}
	}
	walk(t)
	return found
}

// facts prints the call, signature and TableName facts of one file.
func facts(file *ast.File, info *types.Info, emit func(fact), where func(token.Pos) (string, int, int), named func(types.Type) *namedType, own string, fixed map[*types.Var]string, helpers map[string]environmentHelper, factories map[string]string, defaults map[string]environmentDefault, written map[string]fieldValue, heldValues map[*types.Var]writtenOnce) {
	structs(file, info, emit, where)
	protoFiles(file, info, emit, where, named)
	instances(file, info, emit, where, named)
	for _, decl := range file.Decls {
		gen, ok := decl.(*ast.GenDecl)
		if !ok || gen.Tok != token.TYPE {
			continue
		}
		for _, spec := range gen.Specs {
			ts, ok := spec.(*ast.TypeSpec)
			if !ok {
				continue
			}
			obj, ok := info.Defs[ts.Name].(*types.TypeName)
			if !ok || ts.TypeParams != nil {
				continue
			}
			st, ok := obj.Type().Underlying().(*types.Struct)
			if !ok {
				continue
			}
			out := fact{Kind: "model", Type: named(obj.Type())}
			if out.Type == nil {
				continue
			}
			out.File, out.Line, out.Column = where(ts.Name.Pos())
			for i := 0; i < st.NumFields(); i++ {
				v := st.Field(i)
				_, line, column := where(v.Pos())
				out.ModelFields = append(out.ModelFields, modelField{
					Name:     v.Name(),
					Embedded: v.Embedded(),
					Tag:      st.Tag(i),
					Line:     line,
					Column:   column,
					Kind:     gormKind(v.Type()),
					Type:     named(v.Type()),
				})
			}
			emit(out)
		}
	}
	for _, decl := range file.Decls {
		fn, ok := decl.(*ast.FuncDecl)
		if !ok {
			continue
		}
		if obj, ok := info.Defs[fn.Name].(*types.Func); ok {
			sig := obj.Type().(*types.Signature)
			found := []*namedType{}
			for _, tuple := range []*types.Tuple{sig.Params(), sig.Results()} {
				for i := 0; i < tuple.Len(); i++ {
					found = append(found, namedIn(tuple.At(i).Type(), named)...)
				}
			}
			if len(found) > 0 {
				f, line, column := where(fn.Name.Pos())
				emit(fact{Kind: "signature", File: f, Line: line, Column: column, Types: found})
			}
		}
		if fn.Body == nil {
			continue
		}
		if fn.Recv != nil && fn.Name.Name == "TableName" && fn.Type.Params.NumFields() == 0 && len(fn.Body.List) == 1 {
			if ret, ok := fn.Body.List[0].(*ast.ReturnStmt); ok && len(ret.Results) == 1 {
				if value := info.Types[ret.Results[0]].Value; value != nil && value.Kind() == constant.String {
					if obj, ok := info.Defs[fn.Name].(*types.Func); ok {
						if t := named(obj.Type().(*types.Signature).Recv().Type()); t != nil {
							f, line, column := where(fn.Pos())
							emit(fact{Kind: "table_name", File: f, Line: line, Column: column, Type: t, Table: constant.StringVal(value)})
						}
					}
				}
			}
		}
	}
	// Calls anywhere in the file: functions, and func literals in package
	// variables (a migration table).
	flows := newFlow(file, info)
	flows.fixed = fixed
	for _, decl := range file.Decls {
		switch d := decl.(type) {
		case *ast.FuncDecl:
			flows.function(d.Body, state{})
		case *ast.GenDecl:
			flows.expressions(d, nil)
		}
	}
	literals, results := once(file, info)
	// References: a variable, struct field or package variable is named by
	// the position of its declaration, so every use of one object, in any
	// file of the module, gives the same text; a call by its own position.
	objectRef := func(obj types.Object) string {
		v, ok := obj.(*types.Var)
		if !ok {
			return ""
		}
		f, line, column := where(v.Pos())
		if f == "" {
			return ""
		}
		return fmt.Sprintf("o:%s:%d:%d", f, line, column)
	}
	var reference func(ast.Expr) string
	reference = func(e ast.Expr) string {
		switch x := ast.Unparen(e).(type) {
		case *ast.Ident:
			obj := info.Uses[x]
			if obj == nil {
				obj = info.Defs[x]
			}
			return objectRef(obj)
		case *ast.SelectorExpr:
			if selection := info.Selections[x]; selection != nil {
				if selection.Kind() == types.FieldVal {
					return objectRef(selection.Obj())
				}
				return ""
			}
			return objectRef(info.Uses[x.Sel])
		case *ast.CallExpr:
			// The opening parenthesis: a call and the call it is made on
			// (r.With(m).Get(...)) start at the same position.
			f, line, column := where(x.Lparen)
			return fmt.Sprintf("c:%s:%d:%d", f, line, column)
		case *ast.UnaryExpr:
			if x.Op == token.AND {
				return reference(x.X)
			}
		case *ast.StarExpr:
			return reference(x.X)
		}
		return ""
	}
	called := func(fun ast.Expr) *types.Func {
		var obj types.Object
		switch x := ast.Unparen(fun).(type) {
		case *ast.Ident:
			obj = info.Uses[x]
		case *ast.SelectorExpr:
			if selection := info.Selections[x]; selection != nil {
				obj = selection.Obj()
			} else {
				obj = info.Uses[x.Sel]
			}
		case *ast.IndexExpr: // an instantiated generic function
			return nil
		}
		fn, _ := obj.(*types.Func)
		return fn
	}
	functionRef := func(fn *types.Func) string {
		if fn == nil {
			return ""
		}
		f, line, column := where(fn.Pos())
		if f == "" {
			return ""
		}
		return fmt.Sprintf("f:%s:%d:%d", f, line, column)
	}
	// The function an argument names; for a call that passes no function
	// value, the function it calls, which returns the handler (a factory).
	// The module function a conversion to a func type wraps
	// (http.HandlerFunc(a.Token)), else nil.
	converted := func(e ast.Expr) *types.Func {
		call, ok := ast.Unparen(e).(*ast.CallExpr)
		if !ok || len(call.Args) != 1 || !info.Types[call.Fun].IsType() {
			return nil
		}
		if _, ok := info.Types[call.Fun].Type.Underlying().(*types.Signature); !ok {
			return nil
		}
		return called(call.Args[0])
	}
	// Variables assigned only such conversions of one function
	// (token := http.HandlerFunc(a.Token)), to the function.
	wrapping := map[types.Object]*types.Func{}
	reassigned := map[types.Object]bool{}
	bind := func(name ast.Expr, value ast.Expr) {
		id, ok := ast.Unparen(name).(*ast.Ident)
		if !ok {
			return
		}
		obj := info.Defs[id]
		if obj == nil {
			obj = info.Uses[id]
		}
		if obj == nil {
			return
		}
		fn := converted(value)
		if previous, seen := wrapping[obj]; fn == nil || (seen && previous != fn) {
			reassigned[obj] = true
		}
		wrapping[obj] = fn
	}
	ast.Inspect(file, func(node ast.Node) bool {
		switch n := node.(type) {
		case *ast.AssignStmt:
			if len(n.Lhs) == len(n.Rhs) {
				for i := range n.Lhs {
					bind(n.Lhs[i], n.Rhs[i])
				}
			} else {
				for _, left := range n.Lhs {
					bind(left, nil)
				}
			}
		case *ast.ValueSpec:
			for i, name := range n.Names {
				if i < len(n.Values) {
					bind(name, n.Values[i])
				}
			}
		}
		return true
	})
	wrapped := func(id *ast.Ident) *types.Func {
		obj := info.Uses[id]
		if obj == nil || reassigned[obj] {
			return nil
		}
		return wrapping[obj]
	}
	function := func(arg ast.Expr) string {
		arg = ast.Unparen(arg)
		// A function converted to a handler type, directly, through a
		// variable holding the conversion, or through that variable's
		// ServeHTTP method value (token.ServeHTTP).
		if fn := converted(arg); fn != nil {
			return functionRef(fn)
		}
		if selector, ok := arg.(*ast.SelectorExpr); ok && selector.Sel.Name == "ServeHTTP" {
			if id, ok := ast.Unparen(selector.X).(*ast.Ident); ok {
				if fn := wrapped(id); fn != nil {
					return functionRef(fn)
				}
			}
		}
		if id, ok := arg.(*ast.Ident); ok {
			if fn := wrapped(id); fn != nil {
				return functionRef(fn)
			}
		}
		if call, ok := arg.(*ast.CallExpr); ok {
			// A call given a function (or a value of a func type such as
			// http.HandlerFunc) wraps it, as a middleware does: what runs
			// is not known.
			for _, inner := range call.Args {
				if t := info.TypeOf(inner); t != nil {
					if _, ok := t.Underlying().(*types.Signature); ok {
						return ""
					}
				}
			}
			arg = call.Fun
		}
		if fn := called(arg); fn != nil {
			return functionRef(fn)
		}
		// A variable the module writes once, followed to the function it
		// holds or the factory that made it (heldFunction).
		return functionRef(heldFunction(arg, info, heldValues, 0))
	}
	var wrappedFunction func(arg ast.Expr) string
	wrappedFunction = func(arg ast.Expr) string {
		call, ok := ast.Unparen(arg).(*ast.CallExpr)
		if !ok {
			return ""
		}
		found := ""
		for _, inner := range call.Args {
			var fn *types.Func
			ref := ""
			// Only a value of a func type is what a wrapper runs: a
			// factory call of the module giving anything else (a
			// configuration) is not.
			funcTyped := false
			if t := info.TypeOf(inner); t != nil {
				_, funcTyped = t.Underlying().(*types.Signature)
			}
			switch x := ast.Unparen(inner).(type) {
			case *ast.Ident, *ast.SelectorExpr:
				fn = called(x)
				if fn == nil && funcTyped {
					// A variable the module writes once (heldFunction).
					fn = heldFunction(x, info, heldValues, 0)
				}
			case *ast.CallExpr:
				// A value the wrapper could hand back as what it returns
				// (its result's type takes the value): a factory call
				// given no function value (routing.Wrap(hs.Notifiers())),
				// the factory; a wrapper call given one
				// (Wrap(s.guard(s.create, "x"))), the one function it
				// wraps, followed the same way. A func-typed setting a
				// middleware factory takes (Require(fromParam("id"), x)),
				// which its result's type does not take, is not followed.
				result := info.TypeOf(call)
				if !funcTyped || result == nil || !types.AssignableTo(info.TypeOf(inner), result) {
					break
				}
				if fn = heldFunction(x, info, heldValues, 0); fn == nil {
					ref = wrappedFunction(x)
				}
			}
			if fn == nil && ref == "" {
				fn = converted(inner)
			}
			if ref == "" {
				ref = functionRef(fn)
			}
			if ref == "" {
				continue
			}
			if found != "" && found != ref {
				return ""
			}
			found = ref
		}
		return found
	}
	literalParameter := func(arg ast.Expr) string {
		literal, ok := ast.Unparen(arg).(*ast.FuncLit)
		if !ok || literal.Type.Params == nil || len(literal.Type.Params.List) == 0 || len(literal.Type.Params.List[0].Names) == 0 {
			return ""
		}
		return objectRef(info.Defs[literal.Type.Params.List[0].Names[0]])
	}
	callbackParameter := func(arg ast.Expr) string {
		switch x := ast.Unparen(arg).(type) {
		case *ast.Ident, *ast.SelectorExpr:
		case *ast.CallExpr:
			// A call of the module's function that returns a func literal
			// (r.Route("/x", routes(api))): the literal's first parameter.
			return factories[functionRef(called(x.Fun))]
		default:
			return ""
		}
		fn := called(arg)
		if fn == nil || functionRef(fn) == "" {
			return ""
		}
		params := fn.Type().(*types.Signature).Params()
		if params.Len() == 0 {
			return ""
		}
		return objectRef(params.At(0))
	}
	// A named type of a library outside the module and the standard
	// library (a router), through pointers.
	library := func(t types.Type) *types.Named {
		if p, ok := t.(*types.Pointer); ok {
			t = p.Elem()
		}
		n, ok := types.Unalias(t).(*types.Named)
		if !ok || n.Obj().Pkg() == nil {
			return nil
		}
		path := n.Obj().Pkg().Path()
		if !strings.Contains(strings.Split(path, "/")[0], ".") {
			return nil
		}
		if f, _, _ := where(n.Obj().Pos()); f != "" {
			return nil
		}
		return n
	}
	// "return": a library-typed variable a module function returns (a
	// router it builds), so a router mounted from the call's result is
	// that variable; or the call whose library-typed result it returns (a
	// query it starts).
	for _, decl := range file.Decls {
		fd, ok := decl.(*ast.FuncDecl)
		if !ok || fd.Body == nil {
			continue
		}
		fn, _ := info.Defs[fd.Name].(*types.Func)
		callee := functionRef(fn)
		if callee == "" {
			continue
		}
		ast.Inspect(fd.Body, func(node ast.Node) bool {
			switch n := node.(type) {
			case *ast.FuncLit:
				return false
			case *ast.ReturnStmt:
				if len(n.Results) == 0 || library(info.TypeOf(n.Results[0])) == nil {
					return true
				}
				switch ast.Unparen(n.Results[0]).(type) {
				case *ast.Ident, *ast.CallExpr:
				default:
					return true
				}
				if r := reference(n.Results[0]); r != "" {
					out := fact{Kind: "return", Callee: callee, Operand: r}
					out.File, out.Line, out.Column = where(n.Pos())
					emit(out)
				}
			}
			return true
		})
	}
	// The variable or field each call's result is assigned to; and, as
	// "alias" facts, a library-typed variable, field or parameter assigned
	// to another (a struct field set from a constructor's parameter).
	// The blocks that run only when a value holds an asserted type: the
	// body of "if v, ok := x.(T); ok" and a type switch case naming one
	// type, with the guard each sets.
	type guardedBlock struct {
		start, end token.Pos
		guard      guard
	}
	var guarded []guardedBlock
	assertion := func(x ast.Expr, t types.Type) (guard, bool) {
		r := reference(x)
		if r == "" || t == nil {
			return guard{}, false
		}
		if types.IsInterface(t) {
			return guard{Ref: r, Interface: true}, true
		}
		n := named(t)
		if n == nil {
			return guard{}, false
		}
		return guard{Ref: r, Type: n}, true
	}
	ast.Inspect(file, func(node ast.Node) bool {
		switch n := node.(type) {
		case *ast.IfStmt:
			init, ok := n.Init.(*ast.AssignStmt)
			if !ok || len(init.Lhs) != 2 || len(init.Rhs) != 1 {
				return true
			}
			assert, ok := ast.Unparen(init.Rhs[0]).(*ast.TypeAssertExpr)
			okName, isIdent := init.Lhs[1].(*ast.Ident)
			cond, condIdent := ast.Unparen(n.Cond).(*ast.Ident)
			if !ok || assert.Type == nil || !isIdent || !condIdent || cond.Name != okName.Name {
				return true
			}
			if g, ok := assertion(assert.X, info.TypeOf(assert.Type)); ok {
				guarded = append(guarded, guardedBlock{n.Body.Pos(), n.Body.End(), g})
			}
		case *ast.TypeSwitchStmt:
			var x ast.Expr
			switch a := n.Assign.(type) {
			case *ast.AssignStmt:
				if len(a.Rhs) == 1 {
					if t, ok := ast.Unparen(a.Rhs[0]).(*ast.TypeAssertExpr); ok {
						x = t.X
					}
				}
			case *ast.ExprStmt:
				if t, ok := ast.Unparen(a.X).(*ast.TypeAssertExpr); ok {
					x = t.X
				}
			}
			if x == nil {
				return true
			}
			for _, s := range n.Body.List {
				clause, ok := s.(*ast.CaseClause)
				if !ok || len(clause.List) != 1 {
					continue
				}
				if id, ok := clause.List[0].(*ast.Ident); ok && id.Name == "nil" {
					continue
				}
				if g, ok := assertion(x, info.TypeOf(clause.List[0])); ok && len(clause.Body) > 0 {
					guarded = append(guarded, guardedBlock{clause.Body[0].Pos(), clause.End(), g})
				}
			}
		}
		return true
	})
	// The call whose func literal argument each call is written in: the
	// innermost func literal around it, when that literal is an argument.
	enclosing := map[*ast.CallExpr]*ast.CallExpr{}
	var stack []ast.Node
	ast.Inspect(file, func(node ast.Node) bool {
		if node == nil {
			stack = stack[:len(stack)-1]
			return true
		}
		if call, ok := node.(*ast.CallExpr); ok {
			for i := len(stack) - 1; i > 0; i-- {
				literal, ok := stack[i].(*ast.FuncLit)
				if !ok {
					continue
				}
				if around, ok := stack[i-1].(*ast.CallExpr); ok {
					for _, arg := range around.Args {
						if arg == literal {
							enclosing[call] = around
						}
					}
				}
				break
			}
		}
		stack = append(stack, node)
		return true
	})
	assigned := map[*ast.CallExpr]string{}
	alias := func(left string, right ast.Expr) {
		if left == "" {
			return
		}
		if _, ok := ast.Unparen(right).(*ast.CallExpr); ok {
			return
		}
		if library(info.TypeOf(right)) == nil {
			return
		}
		if r := reference(right); r != "" {
			out := fact{Kind: "alias", Assigned: left, Operand: r}
			out.File, out.Line, out.Column = where(right.Pos())
			emit(out)
		}
	}
	ast.Inspect(file, func(node ast.Node) bool {
		switch n := node.(type) {
		case *ast.AssignStmt:
			if len(n.Lhs) == len(n.Rhs) {
				for i, right := range n.Rhs {
					if call, ok := ast.Unparen(right).(*ast.CallExpr); ok {
						assigned[call] = reference(n.Lhs[i])
					} else {
						alias(reference(n.Lhs[i]), right)
					}
				}
			} else if len(n.Rhs) == 1 {
				if call, ok := ast.Unparen(n.Rhs[0]).(*ast.CallExpr); ok {
					assigned[call] = reference(n.Lhs[0])
				}
			}
		case *ast.ValueSpec:
			for i, right := range n.Values {
				if i >= len(n.Names) {
					break
				}
				if call, ok := ast.Unparen(right).(*ast.CallExpr); ok {
					assigned[call] = objectRef(info.Defs[n.Names[i]])
				} else {
					alias(objectRef(info.Defs[n.Names[i]]), right)
				}
			}
		case *ast.KeyValueExpr:
			if key, ok := n.Key.(*ast.Ident); ok {
				if v, ok := info.Uses[key].(*types.Var); ok && v.IsField() {
					if call, ok := ast.Unparen(n.Value).(*ast.CallExpr); ok {
						assigned[call] = objectRef(v)
					} else {
						alias(objectRef(v), n.Value)
					}
				}
			}
		}
		return true
	})
	var describe func(arg ast.Expr) argument
	describe = func(arg ast.Expr) argument {
		a := argument{}
		arg = stringPointerArgument(arg, info)
		if val := stringValue(arg, info, flows); val.known {
			a.Texts = val.texts
		} else if values, ok := stringsValue(arg, info, flows, literals); ok {
			a.Strings = values
		} else if selector, ok := ast.Unparen(arg).(*ast.SelectorExpr); ok {
			if id, ok := selector.X.(*ast.Ident); ok {
				if v, ok := info.Uses[id].(*types.Var); ok {
					if r, ok := results[v]; ok {
						_, line, column := where(r.call.Pos())
						a.Result = &resultField{line, column, r.index, selector.Sel.Name}
					}
				}
			}
		} else {
			// b after b, err := json.Marshal(v), through conversions
			// (sarama.ByteEncoder(b), []byte(s)): the call whose result
			// the variable holds, with no field.
			inner := ast.Unparen(arg)
			for {
				call, ok := inner.(*ast.CallExpr)
				if !ok || len(call.Args) != 1 || !info.Types[call.Fun].IsType() {
					break
				}
				inner = ast.Unparen(call.Args[0])
			}
			if id, ok := inner.(*ast.Ident); ok {
				if v, ok := info.Uses[id].(*types.Var); ok {
					if r, ok := results[v]; ok {
						_, line, column := where(r.call.Pos())
						a.Result = &resultField{line, column, r.index, ""}
					}
				}
			}
		}
		a.Field = fieldPath(arg, info)
		if a.Field == "" {
			// One field of a tagged configuration struct (cfg.SingleHostAddress,
			// cfg *RedisCacheConfig): the key of that field alone.
			if keys := fieldKeys(arg, info); len(keys) == 1 && taggedChain(arg, info) && configChain(arg, info) {
				a.Field = keys[0]
			}
		}
		a.Config = configPath(arg, info)
		if a.Env == "" && a.Texts == nil {
			// A field an env library sets from the variable its tag names.
			if name, fallback := envName(arg, info); name != "" {
				a.Env, a.Default = name, fallback
			}
		}
		if a.Env == "" && a.Texts == nil {
			// A call of the module's helper returning a variable's value
			// (getEnv("TOPIC", "orders")).
			if call, ok := ast.Unparen(arg).(*ast.CallExpr); ok {
				if v, ok := helperValue(info, call, helpers, functionRef(called(call.Fun))); ok {
					a.Env, a.Default = v.env, v.fallback
				}
			}
		}
		if a.Env == "" && a.Texts == nil && a.Config == "" {
			// A struct field the module writes once (writtenFields).
			if sel, ok := ast.Unparen(arg).(*ast.SelectorExpr); ok {
				if s := info.Selections[sel]; s != nil && s.Kind() == types.FieldVal {
					if v, ok := written[objectRef(s.Obj())]; ok && v.function == "" {
						if v.env != "" {
							a.Env, a.Default = v.env, v.fallback
						} else if v.text != nil {
							a.Texts = []string{*v.text}
						} else if v.config != "" {
							a.Config = v.config
						}
					}
				}
			}
		}
		if call, ok := ast.Unparen(arg).(*ast.CallExpr); ok && len(call.Args) == 1 {
			if sel, ok := call.Fun.(*ast.SelectorExpr); ok {
				if fn, ok := info.Uses[sel.Sel].(*types.Func); ok && fn.Pkg() != nil &&
					environmentLookups[fn.Pkg().Path()+"."+fn.Name()] {
					if val := stringValue(call.Args[0], info, flows); val.known && len(val.texts) == 1 {
						a.Env = val.texts[0]
					}
				}
			}
		}
		// A call of the module's function returning a variable's value or
		// a fixed text, or a package variable it initializes
		// (environmentDefaults).
		if a.Env == "" && a.Texts == nil {
			var ref string
			switch x := ast.Unparen(arg).(type) {
			case *ast.CallExpr:
				if len(x.Args) == 0 {
					if fn := called(x.Fun); fn != nil {
						ref = functionRef(fn)
					}
				}
			case *ast.Ident:
				if v, ok := info.Uses[x].(*types.Var); ok {
					ref = objectRef(v)
				}
			case *ast.SelectorExpr:
				if v, ok := info.Uses[x.Sel].(*types.Var); ok {
					ref = objectRef(v)
				}
			}
			if d, ok := defaults[ref]; ok && ref != "" {
				a.Env, a.Default = d.name, d.fallback
			}
		}
		if a.Env != "" && a.Field != "" && a.Config == "" && !configChain(arg, info) {
			// A chain of fields set from an environment variable that no
			// file is decoded into: no file's key, the variable alone.
			a.Field = ""
		}
		if len(a.Texts) == 1 && strings.Count(a.Texts[0], Placeholder) == 1 {
			// The one operand of a concatenation not fixed, when the
			// program reads it from its configuration or environment.
			var operands []ast.Expr
			if call, ok := ast.Unparen(arg).(*ast.CallExpr); ok && !call.Ellipsis.IsValid() {
				if fn := calleeFunc(call, info); fn != nil && fn.Pkg() != nil && fn.Pkg().Path() == "path" && fn.Name() == "Join" {
					for _, a := range call.Args {
						operands = append(operands, ast.Unparen(a))
					}
				}
			}
			if sum, ok := ast.Unparen(arg).(*ast.BinaryExpr); ok && sum.Op == token.ADD {
				var flatten func(ast.Expr)
				flatten = func(e ast.Expr) {
					if b, ok := ast.Unparen(e).(*ast.BinaryExpr); ok && b.Op == token.ADD {
						flatten(b.X)
						flatten(b.Y)
						return
					}
					operands = append(operands, ast.Unparen(e))
				}
				flatten(sum)
			}
			var open []ast.Expr
			for _, operand := range operands {
				if v := stringValue(operand, info, flows); !v.known {
					open = append(open, operand)
				}
			}
			if len(open) == 1 {
				if part := describe(open[0]); part.Texts == nil && (part.Config != "" || part.Env != "") {
					a.Part = &argument{Config: part.Config, Env: part.Env, Default: part.Default}
				}
			}
		}
		return a
	}
	ast.Inspect(file, func(node ast.Node) bool {
		if literal, ok := node.(*ast.CompositeLit); ok {
			t := info.TypeOf(literal)
			if t == nil {
				return true
			}
			if _, ok := t.Underlying().(*types.Struct); !ok {
				return true
			}
			n := named(t)
			if n == nil || n.Package == own {
				return true
			}
			out := fact{Kind: "literal", Type: n}
			out.File, out.Line, out.Column = where(literal.Pos())
			for _, e := range literal.Elts {
				kv, ok := e.(*ast.KeyValueExpr)
				if !ok {
					continue
				}
				key, ok := kv.Key.(*ast.Ident)
				if !ok {
					continue
				}
				value := kv.Value
				if unary, ok := value.(*ast.UnaryExpr); ok && unary.Op == token.AND {
					value = unary.X
				}
				el := element{key.Name, describe(value)}
				// The element's named type (River's InsertManyParams{Args:
				// SortArgs{}} inserts a job of that type).
				el.Type = named(info.TypeOf(value))
				out.Elements = append(out.Elements, el)
			}
			if len(out.Elements) > 0 {
				emit(out)
			}
			return true
		}
		call, ok := node.(*ast.CallExpr)
		if !ok {
			return true
		}
		// "held_call": a call of a module function (by name, not on a
		// receiver) whose first result is library-typed, so the value a
		// function returns (a query it starts) reaches the call's result.
		if id, isIdent := ast.Unparen(call.Fun).(*ast.Ident); isIdent {
			if fn, _ := info.Uses[id].(*types.Func); fn != nil {
				results := fn.Type().(*types.Signature).Results()
				if callee := functionRef(fn); callee != "" && results.Len() > 0 && library(results.At(0).Type()) != nil {
					out := fact{Kind: "held_call", Callee: callee, Self: reference(call), Assigned: assigned[call]}
					out.File, out.Line, out.Column = where(call.Pos())
					emit(out)
				}
			}
		}
		// A call of the module's own environment helper
		// (mustMapEnv(&addr, "CART_ADDR")): the variable's name, at the
		// parameter the helper passes on to the lookup.
		if fn := called(call.Fun); fn != nil {
			if h, ok := helpers[functionRef(fn)]; ok && h.index < len(call.Args) {
				f, line, column := where(call.Pos())
				emit(fact{
					Kind: "call", File: f, Line: line, Column: column,
					Method: h.method, Declared: h.declared, Via: fn.Name(),
					Arguments: []argument{describe(call.Args[h.index])},
				})
			}
		}
		// A gRPC or Connect server registration: the type of the value
		// that serves the service, and where its methods are declared.
		if fn := called(call.Fun); fn != nil {
			if out, ok := serverRegistration(fn, call, info, named, where); ok {
				emit(out)
			}
		}
		// A call of the module's own function that gives an interface
		// parameter (v any) a value whose static type is a named type the
		// module declares ("interface_pass"): code inside the function that
		// works on whatever it is given (a save helper handing it to an
		// ORM) works on that type for this caller.
		if fn := called(call.Fun); fn != nil {
			if callee := functionRef(fn); callee != "" {
				params := fn.Type().(*types.Signature).Params()
				out := fact{Kind: "interface_pass", Callee: callee}
				for i, arg := range call.Args {
					if i >= params.Len() || !types.IsInterface(params.At(i).Type()) {
						continue
					}
					t := info.TypeOf(arg)
					if t == nil || types.IsInterface(t) {
						continue
					}
					n := named(t)
					parameter := objectRef(params.At(i))
					if n == nil || n.File == "" || parameter == "" {
						continue
					}
					out.Typed = append(out.Typed, typedArgument{Ref: reference(arg), Parameter: parameter, Type: n, Index: i})
				}
				if len(out.Typed) > 0 {
					out.File, out.Line, out.Column = where(call.Pos())
					emit(out)
				}
			}
		}
		// A call of the module's own function that passes a value of a
		// library type, or net/http's request or response writer: which
		// parameter receives it ("pass").
		if fn := called(call.Fun); fn != nil {
			if callee := functionRef(fn); callee != "" {
				params := fn.Type().(*types.Signature).Params()
				out := fact{Kind: "pass", Callee: callee}
				for i, arg := range call.Args {
					if i >= params.Len() || (library(info.TypeOf(arg)) == nil && !netHTTP(info.TypeOf(arg))) {
						continue
					}
					if r := reference(arg); r != "" {
						out.Arguments = append(out.Arguments, argument{Ref: r, Parameter: objectRef(params.At(i))})
					}
				}
				// A value held as an interface handed on to another
				// interface parameter (a helper passing its v any on) is
				// followed too: what its caller gave it travels on.
				handsOn := false
				for i, arg := range call.Args {
					if i >= params.Len() || !types.IsInterface(params.At(i).Type()) {
						continue
					}
					parameter := objectRef(params.At(i))
					t := info.TypeOf(arg)
					if parameter == "" || t == nil {
						continue
					}
					typed := typedArgument{Ref: reference(arg), Parameter: parameter}
					if types.IsInterface(t) {
						typed.Interface = true
						handsOn = handsOn || typed.Ref != ""
					} else {
						typed.Type = named(t)
					}
					out.Typed = append(out.Typed, typed)
				}
				if len(out.Arguments) > 0 || handsOn {
					for _, block := range guarded {
						if block.start <= call.Pos() && call.Pos() < block.end {
							out.Guards = append(out.Guards, block.guard)
						}
					}
					out.File, out.Line, out.Column = where(call.Pos())
					emit(out)
				}
			} else if fn.Type().(*types.Signature).Recv() == nil && fn.Pkg() != nil {
				// A library constructor: a package function whose first
				// result is a type of its own package (gin.Default).
				results := fn.Type().(*types.Signature).Results()
				if results.Len() > 0 {
					if n := library(results.At(0).Type()); n != nil && n.Obj().Pkg() == fn.Pkg() {
						out := fact{Kind: "new", Type: named(n), Method: fn.Name(), Declared: fn.Pkg().Path(), Assigned: assigned[call], Self: reference(call)}
						out.File, out.Line, out.Column = where(call.Pos())
						emit(out)
					}
				}
			}
		}
		selector, ok := call.Fun.(*ast.SelectorExpr)
		if !ok {
			return true
		}
		// encoding/json's Marshal and MarshalIndent: the named type of the
		// value serialized, which a message whose body they make carries.
		if function, ok := info.Uses[selector.Sel].(*types.Func); ok && len(call.Args) >= 1 {
			if pkg := function.Pkg(); pkg != nil && pkg.Path() == "encoding/json" &&
				(function.Name() == "Marshal" || function.Name() == "MarshalIndent") {
				f, line, column := where(call.Pos())
				// encoding/json serializes the dynamic type of an interface
				// value, which the static type does not give.
				value := argument{Type: named(info.TypeOf(call.Args[0]))}
				if t := info.TypeOf(call.Args[0]); t != nil && types.IsInterface(t) {
					value = argument{Interface: true}
				}
				emit(fact{
					Kind: "call", File: f, Line: line, Column: column,
					Method: function.Name(), Declared: "encoding/json",
					Arguments: []argument{value},
				})
				return true
			}
		}
		// The standard library's environment lookups (os.Getenv,
		// os.LookupEnv, syscall.Getenv): the variable's name, as the
		// constant folding and the flows below give it.
		if function, ok := info.Uses[selector.Sel].(*types.Func); ok && len(call.Args) == 1 {
			if pkg := function.Pkg(); pkg != nil && environmentLookups[pkg.Path()+"."+function.Name()] {
				f, line, column := where(call.Pos())
				emit(fact{
					Kind: "call", File: f, Line: line, Column: column,
					Method: function.Name(), Declared: pkg.Path(),
					Arguments: []argument{describe(call.Args[0])},
				})
				return true
			}
		}
		// Job queue constructors whose first argument names the job's
		// type (asynq.NewTask(typename, payload)).
		if function, ok := info.Uses[selector.Sel].(*types.Func); ok && len(call.Args) >= 1 {
			described := 0
			if pkg := function.Pkg(); pkg != nil {
				described = describedFunction(pkg.Path(), function.Name(), queryBuilderShape(pkg))
				if isQueryBuilder(pkg) && function.Type().(*types.Signature).Recv() == nil {
					// A query builder's statement starts here
					// (squirrel's Select(columns...)): every argument,
					// and the call, so the chain on it is one statement.
					described = len(call.Args)
				}
			}
			if pkg := function.Pkg(); pkg != nil && described > 0 {
				noteQueryBuilder(pkg, emit)
				f, line, column := where(call.Pos())
				out := fact{
					Kind: "call", File: f, Line: line, Column: column,
					Method: function.Name(), Declared: pkg.Path(),
				}
				if described == len(call.Args) && isQueryBuilder(pkg) {
					out.Self = reference(call)
					out.Assigned = assigned[call]
					if function.Type().(*types.Signature).Recv() != nil {
						// The builder a table method is called on.
						out.Operand = reference(selector.X)
					}
				}
				for i, arg := range call.Args {
					if i >= described {
						break
					}
					a := describe(arg)
					if described == len(call.Args) && isQueryBuilder(pkg) {
						a.Ref = reference(arg)
						a.Entries = mapEntries(arg, info, named, where, maxMapDepth)
					}
					out.Arguments = append(out.Arguments, a)
				}
				// A generic function's type arguments (River's
				// AddWorker[T] registers the worker of job arguments T).
				if instance, ok := info.Instances[selector.Sel]; ok {
					for i := 0; i < instance.TypeArgs.Len(); i++ {
						out.TypeArguments = append(out.TypeArguments, typeArgument{Type: named(instance.TypeArgs.At(i))})
					}
				}
				// A constructor argument's results (River's
				// NewPeriodicJob(schedule, func() (JobArgs, *InsertOpts),
				// opts) inserts what the function returns): the static type
				// of each return statement's first result in a function
				// literal, as type arguments.
				if index, ok := returnedJobs[pkg.Path()+"."+function.Name()]; ok && index < len(call.Args) {
					if literal, ok := ast.Unparen(call.Args[index]).(*ast.FuncLit); ok {
						ast.Inspect(literal.Body, func(n ast.Node) bool {
							switch n := n.(type) {
							case *ast.FuncLit:
								return false
							case *ast.ReturnStmt:
								if len(n.Results) > 0 {
									if t := info.TypeOf(n.Results[0]); t != nil {
										out.TypeArguments = append(out.TypeArguments, typeArgument{Type: named(t)})
									}
								}
							}
							return true
						})
					}
				}
				emit(out)
				return true
			}
		}
		// sqlx's package functions running SQL on the Queryer they are
		// given (sqlx.Get(db, &dest, query, args...)): every argument,
		// typed, as a method call's.
		if called, ok := info.Uses[selector.Sel].(*types.Func); ok {
			if pkg := called.Pkg(); pkg != nil && (pkg.Path() == "github.com/jmoiron/sqlx" || strings.HasPrefix(pkg.Path(), "github.com/jmoiron/sqlx/")) && called.Type().(*types.Signature).Recv() == nil {
				f, line, column := where(call.Pos())
				out := fact{Kind: "call", File: f, Line: line, Column: column, Method: called.Name(), Declared: pkg.Path()}
				_, out.NameLine, out.NameColumn = where(selector.Sel.Pos())
				out.Assigned = assigned[call]
				out.Self = reference(call)
				for _, arg := range call.Args {
					a := describe(arg)
					a.Type = named(info.TypeOf(arg))
					if t := info.TypeOf(arg); t != nil && types.IsInterface(t) {
						a.Interface = true
					}
					a.Ref = reference(arg)
					out.Arguments = append(out.Arguments, a)
				}
				emit(out)
				return true
			}
		}
		// Package functions of an API framework registering operations
		// on an API value or making one from a router (Huma's
		// Register(api, op, handler), Get(api, path, handler),
		// humaecho.NewWithGroup(e, group, config)): every argument, typed,
		// and the result types.
		if called, ok := info.Uses[selector.Sel].(*types.Func); ok {
			if pkg := called.Pkg(); pkg != nil && apiPackage(pkg.Path()) && called.Type().(*types.Signature).Recv() == nil {
				f, line, column := where(call.Pos())
				out := fact{Kind: "call", File: f, Line: line, Column: column, Method: called.Name(), Declared: pkg.Path()}
				results := called.Type().(*types.Signature).Results()
				for i := 0; i < results.Len(); i++ {
					out.ResultTypes = append(out.ResultTypes, named(results.At(i).Type()))
				}
				_, out.NameLine, out.NameColumn = where(selector.Sel.Pos())
				out.Assigned = assigned[call]
				out.Self = reference(call)
				for _, arg := range call.Args {
					a := describe(arg)
					a.Type = named(info.TypeOf(arg))
					a.Ref = reference(arg)
					a.Function = function(arg)
					a.Wrapped = wrappedFunction(arg)
					out.Arguments = append(out.Arguments, a)
				}
				emit(out)
				return true
			}
		}
		// go-chi/render's package functions that decode a request body
		// into, or render a response from, their last argument.
		if function, ok := info.Uses[selector.Sel].(*types.Func); ok {
			if pkg := function.Pkg(); pkg != nil && pkg.Path() == "github.com/go-chi/render" && chiRender[function.Name()] {
				f, line, column := where(call.Pos())
				out := fact{Kind: "call", File: f, Line: line, Column: column, Method: function.Name(), Declared: pkg.Path()}
				for _, arg := range call.Args {
					a := argument{Ref: reference(arg), Type: named(info.TypeOf(arg))}
					if t := info.TypeOf(arg); t != nil && types.IsInterface(t) {
						a = argument{Ref: reference(arg), Interface: true}
					}
					out.Arguments = append(out.Arguments, a)
				}
				emit(out)
				return true
			}
		}
		selection := info.Selections[selector]
		if selection == nil || selection.Kind() != types.MethodVal {
			return true
		}
		f, line, column := where(call.Pos())
		out := fact{Kind: "call", File: f, Line: line, Column: column, Method: selector.Sel.Name, Receiver: named(selection.Recv())}
		if pkg := selection.Obj().Pkg(); pkg != nil {
			out.Declared = pkg.Path()
			noteQueryBuilder(pkg, emit)
		}
		results := selection.Obj().Type().(*types.Signature).Results()
		for i := 0; i < results.Len(); i++ {
			if t := named(results.At(i).Type()); t != nil {
				out.Results = append(out.Results, t.Package)
			}
			out.ResultTypes = append(out.ResultTypes, named(results.At(i).Type()))
		}
		_, out.NameLine, out.NameColumn = where(selector.Sel.Pos())
		for _, arg := range call.Args {
			if t := info.TypeOf(arg); t != nil {
				out.Messages = append(out.Messages, messagesIn(t, named)...)
			}
		}
		for i := 0; i < results.Len(); i++ {
			out.Messages = append(out.Messages, messagesIn(results.At(i).Type(), named)...)
		}
		out.Operand = reference(selector.X)
		out.Assigned = assigned[call]
		out.Self = reference(call)
		if around := enclosing[call]; around != nil {
			out.Inside = reference(around)
		}
		out.Ellipsis = call.Ellipsis.IsValid()
		described := 3
		if method, ok := selection.Obj().(*types.Func); ok {
			if out.Callee = functionRef(method); out.Callee != "" && types.IsInterface(selection.Recv()) {
				if iface, ok := selection.Recv().Underlying().(*types.Interface); ok {
					out.Implementers = importedImplementers(iface, method.Pkg())
				}
			}
			if out.Callee != "" && routeShaped(method.Type().(*types.Signature)) {
				// A module method that may register routes: every argument
				// (the paths a helper takes as variadic strings).
				described = len(call.Args)
			}
		}
		if recv := named(selection.Recv()); recv != nil {
			if n, ok := widerCalls[recv.Package+"."+recv.Name+"."+selector.Sel.Name]; ok {
				described = n
			}
		}
		if isQueryBuilder(selection.Obj().Pkg()) {
			// A query builder's clauses name their columns in any
			// argument (Select("id", "url", "title", ...)).
			described = len(call.Args)
		}
		for i, arg := range call.Args {
			a := argument{}
			if i < described {
				a = describe(arg)
				a.Type = named(info.TypeOf(arg))
				if a.Type == nil {
					// A map's values, as a slice's elements: what a
					// finder filling map[int64]*T (xorm's Find) holds.
					a.Type = mapValue(info.TypeOf(arg), named)
				}
				if t := info.TypeOf(arg); t != nil && types.IsInterface(t) {
					a.Interface = true
				}
				a.TypeParameter = typeParameter(info.TypeOf(arg))
				a.Entries = mapEntries(arg, info, named, where, maxMapDepth)
			}
			a.Ref = reference(arg)
			a.Function = function(arg)
			a.Wrapped = wrappedFunction(arg)
			a.Literal = literalParameter(arg)
			a.Callback = callbackParameter(arg)
			out.Arguments = append(out.Arguments, a)
		}
		emit(out)
		return true
	})
	// The module's functions shaped like a route registration: their
	// parameters (and the range variables over them), and the calls of
	// such package functions (method calls are "call" facts above), so a
	// route a helper registers from its parameters is read where the
	// helper is called.
	for _, decl := range file.Decls {
		fd, ok := decl.(*ast.FuncDecl)
		if !ok || fd.Body == nil {
			continue
		}
		fn, _ := info.Defs[fd.Name].(*types.Func)
		if fn == nil {
			continue
		}
		sig := fn.Type().(*types.Signature)
		builtFields(fd, fn, info, objectRef, functionRef, where, emit)
		routeRecords(fd, fn, info, objectRef, functionRef, function, where, emit)
		interfaceFills(fd, fn, info, objectRef, functionRef, where, named, emit)
		if !routeShaped(sig) {
			continue
		}
		out := fact{Kind: "params", Callee: functionRef(fn), Variadic: sig.Variadic()}
		if out.Callee == "" {
			continue
		}
		if sig.Recv() != nil {
			out.Recv = objectRef(sig.Recv())
		}
		index := map[types.Object]int{}
		for i := 0; i < sig.Params().Len(); i++ {
			index[sig.Params().At(i)] = i
			out.Params = append(out.Params, objectRef(sig.Params().At(i)))
			out.Kinds = append(out.Kinds, paramKind(sig.Params().At(i).Type()))
		}
		ast.Inspect(fd.Body, func(n ast.Node) bool {
			r, ok := n.(*ast.RangeStmt)
			if !ok || r.Value == nil {
				return true
			}
			id, ok := ast.Unparen(r.X).(*ast.Ident)
			if !ok {
				return true
			}
			i, ok := index[info.Uses[id]]
			if !ok {
				return true
			}
			if v, ok := r.Value.(*ast.Ident); ok {
				if ref := objectRef(info.Defs[v]); ref != "" {
					out.Ranges = append(out.Ranges, rangeVar{ref, i})
				}
			}
			return true
		})
		emit(out)
	}
	// The module's types serving HTTP, with their methods that may register
	// a route on them.
	for _, decl := range file.Decls {
		gen, ok := decl.(*ast.GenDecl)
		if !ok || gen.Tok != token.TYPE {
			continue
		}
		for _, spec := range gen.Specs {
			ts, ok := spec.(*ast.TypeSpec)
			if !ok || ts.TypeParams != nil {
				continue
			}
			obj, ok := info.Defs[ts.Name].(*types.TypeName)
			if !ok || types.IsInterface(obj.Type()) || !servesHTTP(obj.Type()) {
				continue
			}
			out := fact{Kind: "serves_http"}
			out.File, out.Line, out.Column = where(ts.Name.Pos())
			set := types.NewMethodSet(types.NewPointer(obj.Type()))
			for i := 0; i < set.Len(); i++ {
				method, ok := set.At(i).Obj().(*types.Func)
				if !ok || !routeShaped(method.Type().(*types.Signature)) {
					continue
				}
				if ref := functionRef(method); ref != "" {
					out.Methods = append(out.Methods, ref)
				}
			}
			if len(out.Methods) > 0 {
				emit(out)
			}
		}
	}
	// The text a call of the module's own function or method passes to each
	// of its parameters, where the value is known (constants, locals, +
	// joins): a helper that runs the SQL it is given (fetch(ctx, query))
	// runs the text of every call. Variadic parameters are left out.
	textParams := func(call *ast.CallExpr, fn *types.Func, sig *types.Signature) {
		ref := functionRef(fn)
		if ref == "" || call.Ellipsis.IsValid() {
			return
		}
		out := fact{Kind: "text_param", Callee: ref, Self: reference(call)}
		out.File, out.Line, out.Column = where(call.Pos())
		known := false
		for i, arg := range call.Args {
			if i >= sig.Params().Len() || (sig.Variadic() && i == sig.Params().Len()-1) {
				break
			}
			a := argument{Ref: objectRef(sig.Params().At(i))}
			if val := stringValue(arg, info, flows); val.known && a.Ref != "" {
				a.Texts = val.texts
				known = true
			}
			out.Arguments = append(out.Arguments, a)
		}
		if known {
			emit(out)
		}
	}
	ast.Inspect(file, func(node ast.Node) bool {
		call, ok := node.(*ast.CallExpr)
		if !ok {
			return true
		}
		fn := called(call.Fun)
		if fn == nil {
			return true
		}
		sig, ok := fn.Type().(*types.Signature)
		if !ok {
			return true
		}
		textParams(call, fn, sig)
		if sig.Recv() != nil || !(routeShaped(sig) || holdsLibraryValue(sig, where) || mentionsAPIPackage(sig)) {
			return true
		}
		ref := functionRef(fn)
		if ref == "" {
			return true
		}
		f, line, column := where(call.Pos())
		out := fact{Kind: "module_call", File: f, Line: line, Column: column, Method: fn.Name(), Callee: ref, Self: reference(call), Assigned: assigned[call], Ellipsis: call.Ellipsis.IsValid()}
		if fn.Pkg() != nil {
			out.Declared = fn.Pkg().Path()
		}
		api := mentionsAPIPackage(sig)
		if api {
			for i := 0; i < sig.Results().Len(); i++ {
				out.ResultTypes = append(out.ResultTypes, named(sig.Results().At(i).Type()))
			}
		}
		for _, arg := range call.Args {
			a := describe(arg)
			if api {
				a.Type = named(info.TypeOf(arg))
			}
			a.Ref = reference(arg)
			a.Function = function(arg)
			a.Wrapped = wrappedFunction(arg)
			a.Literal = literalParameter(arg)
			a.Callback = callbackParameter(arg)
			out.Arguments = append(out.Arguments, a)
		}
		emit(out)
		return true
	})
}

// chiRender names go-chi/render's functions whose last argument is the
// request body decoded or the response rendered.
// Package functions of job queue libraries that name a job's type or a
// queue, with how many of their arguments to describe: asynq's
// NewTask(typename, payload) creates a job of that type; Temporal's
// worker.New(client, taskQueue, options) polls that task queue.
var queueFunctions = map[string]int{
	"github.com/hibiken/asynq.NewTask":            1,
	"github.com/hibiken/asynq.NewTaskWithHeaders": 1,
	"go.temporal.io/sdk/worker.New":               2,
	// River: AddWorker[T](workers, worker) registers the worker of the job
	// arguments T (their Kind names the job).
	"github.com/riverqueue/river.AddWorker":       1,
	"github.com/riverqueue/river.AddWorkerSafely": 1,
	"github.com/riverqueue/river.NewPeriodicJob":  1,
	// go-queue's Kafka client: NewPusher(brokers, topic, options...)
	// publishes to topic; MustNewQueue(conf, handler, options...) and
	// NewQueue consume the topic of conf, a KqConf.
	"github.com/zeromicro/go-queue/kq.NewPusher":    2,
	"github.com/zeromicro/go-queue/kq.MustNewQueue": 1,
	"github.com/zeromicro/go-queue/kq.NewQueue":     1,
	// nats.go's micro: WithEndpointSubject(subject) names the subject an
	// endpoint receives on.
	"github.com/nats-io/nats.go/micro.WithEndpointSubject": 1,
}

// Queue functions given a function literal whose results are the jobs they
// insert, by that argument's index (River's NewPeriodicJob calls its
// constructor on each tick and inserts the job arguments it returns).
var returnedJobs = map[string]int{
	"github.com/riverqueue/river.NewPeriodicJob": 1,
}

// notedBuilders holds the paths noteQueryBuilder emitted.
var notedBuilders = map[string]bool{}

// noteQueryBuilder emits a "query_builder" fact for a package with a query
// builder's API (queryBuilderShape), once per path.
func noteQueryBuilder(pkg *types.Package, emit func(fact)) {
	if notedBuilders[pkg.Path()] || !queryBuilderShape(pkg) {
		return
	}
	notedBuilders[pkg.Path()] = true
	emit(fact{Kind: "query_builder", Path: pkg.Path()})
}

// builderShapes caches queryBuilderShape by package.
var builderShapes = map[*types.Package]bool{}

// queryBuilderShape reports whether a package has a SQL query builder's
// API, whatever its path or name (a fork, a vendored copy): package
// functions Insert, Update and Delete each taking a string (or ...string)
// and returning a named type of the package, and Select taking ...string
// and returning a named type whose From method takes a string and returns
// that type; or a statement builder type (statementBuilderShape).
func queryBuilderShape(pkg *types.Package) bool {
	if pkg == nil {
		return false
	}
	if known, ok := builderShapes[pkg]; ok {
		return known
	}
	own := func(t types.Type) *types.Named {
		if p, ok := t.(*types.Pointer); ok {
			t = p.Elem()
		}
		n, ok := types.Unalias(t).(*types.Named)
		if !ok || n.Obj().Pkg() != pkg {
			return nil
		}
		return n
	}
	isString := func(t types.Type) bool {
		b, ok := t.Underlying().(*types.Basic)
		return ok && b.Kind() == types.String
	}
	// One table, or several (Update(tables ...string)).
	tableParameter := func(sig *types.Signature) bool {
		t := sig.Params().At(0).Type()
		if slice, ok := t.(*types.Slice); ok && sig.Variadic() {
			t = slice.Elem()
		}
		return isString(t)
	}
	signature := func(name string) *types.Signature {
		fn, ok := pkg.Scope().Lookup(name).(*types.Func)
		if !ok {
			return nil
		}
		return fn.Type().(*types.Signature)
	}
	shaped := true
	for _, name := range []string{"Insert", "Update", "Delete"} {
		sig := signature(name)
		if sig == nil || sig.Params().Len() != 1 || !tableParameter(sig) || sig.Results().Len() != 1 || own(sig.Results().At(0).Type()) == nil {
			shaped = false
			break
		}
	}
	if shaped {
		sig := signature("Select")
		shaped = false
		if sig != nil && sig.Variadic() && sig.Params().Len() == 1 && sig.Results().Len() == 1 {
			if slice, ok := sig.Params().At(0).Type().(*types.Slice); ok && isString(slice.Elem()) {
				if result := own(sig.Results().At(0).Type()); result != nil {
					if from, _, _ := types.LookupFieldOrMethod(result, true, pkg, "From"); from != nil {
						if fn, ok := from.(*types.Func); ok {
							fs := fn.Type().(*types.Signature)
							shaped = fs.Params().Len() == 1 && isString(fs.Params().At(0).Type()) && fs.Results().Len() == 1 && own(fs.Results().At(0).Type()) == result
						}
					}
				}
			}
		}
	}
	if !shaped {
		shaped = statementBuilderShape(pkg, isString)
	}
	builderShapes[pkg] = shaped
	return shaped
}

// builderClauseMethods are the SQL clauses whose builder method names, by
// its first parameter, the table a statement reads or writes.
var builderClauseMethods = map[string]bool{
	"From": true, "InsertInto": true, "ReplaceInto": true, "Into": true,
	"Update": true, "DeleteFrom": true, "Insert": true, "Delete": true, "Table": true,
}

// statementBuilderShape reports whether a package declares a SQL statement
// builder type, whatever its API's entry points: a named type with a
// method that returns the statement's SQL text and its bind arguments
// (string, []any), with or without an error after them, and a method named
// after a SQL clause that names a table (builderClauseMethods) whose first
// parameter is a string (or ...string). go-sqlbuilder's SelectBuilder.Build,
// squirrel's ToSql and goqu's ToSQL return that pair; a type that only
// formats text returns no argument list, and an ORM session taking the
// models it saves (xorm's Insert(beans ...any)) names no table.
func statementBuilderShape(pkg *types.Package, isString func(types.Type) bool) bool {
	anyList := func(t types.Type) bool {
		slice, ok := t.(*types.Slice)
		if !ok {
			return false
		}
		iface, ok := slice.Elem().Underlying().(*types.Interface)
		return ok && iface.Empty()
	}
	isError := func(t types.Type) bool {
		return types.Identical(t, types.Universe.Lookup("error").Type())
	}
	stringParameter := func(sig *types.Signature) bool {
		if sig.Params().Len() == 0 {
			return false
		}
		t := sig.Params().At(0).Type()
		if slice, ok := t.(*types.Slice); ok && sig.Variadic() && sig.Params().Len() == 1 {
			t = slice.Elem()
		}
		return isString(t)
	}
	scope := pkg.Scope()
	for _, name := range scope.Names() {
		tn, ok := scope.Lookup(name).(*types.TypeName)
		if !ok || !tn.Exported() {
			continue
		}
		named, ok := types.Unalias(tn.Type()).(*types.Named)
		if !ok {
			continue
		}
		methods := types.NewMethodSet(types.NewPointer(named))
		builds, clause := false, false
		for i := 0; i < methods.Len(); i++ {
			fn, ok := methods.At(i).Obj().(*types.Func)
			if !ok {
				continue
			}
			sig := fn.Type().(*types.Signature)
			results := sig.Results()
			if (results.Len() == 2 || (results.Len() == 3 && isError(results.At(2).Type()))) &&
				isString(results.At(0).Type()) && anyList(results.At(1).Type()) {
				builds = true
			}
			if builderClauseMethods[fn.Name()] && stringParameter(sig) {
				clause = true
			}
		}
		if builds && clause {
			return true
		}
	}
	return false
}

// describedFunction is how many arguments of a package function call to
// describe: a job queue function's (queueFunctions), or the first of a SQL
// query builder's package function that names the table a statement reads
// or writes (squirrel's Insert, Replace, Update and Delete; goqu's From,
// Insert, Update and Delete); 0 for other functions.
// apiPackage reports whether a package belongs to an API framework that
// registers operations through package functions (Huma, any major, and its
// adapters).
func apiPackage(path string) bool {
	return path == "github.com/danielgtaylor/huma" || strings.HasPrefix(path, "github.com/danielgtaylor/huma/")
}

// mentionsAPIPackage reports whether a signature takes or returns a type of
// an API framework package (a module function wrapping its registration, or
// making its API from a router).
func mentionsAPIPackage(sig *types.Signature) bool {
	check := func(t types.Type) bool {
		if p, ok := t.(*types.Pointer); ok {
			t = p.Elem()
		}
		named, ok := types.Unalias(t).(*types.Named)
		return ok && named.Obj().Pkg() != nil && apiPackage(named.Obj().Pkg().Path())
	}
	for _, tuple := range []*types.Tuple{sig.Params(), sig.Results()} {
		for i := 0; i < tuple.Len(); i++ {
			if check(tuple.At(i).Type()) {
				return true
			}
		}
	}
	return false
}

func describedFunction(path, name string, shaped bool) int {
	if n := queueFunctions[path+"."+name]; n > 0 {
		return n
	}
	switch {
	case path == "github.com/Masterminds/squirrel" || shaped:
		if name == "Insert" || name == "Replace" || name == "Update" || name == "Delete" ||
			name == "InsertInto" || name == "ReplaceInto" || name == "DeleteFrom" {
			return 1
		}
	case path == "github.com/doug-martin/goqu" || strings.HasPrefix(path, "github.com/doug-martin/goqu/"):
		if name == "From" || name == "Insert" || name == "Update" || name == "Delete" {
			return 1
		}
	}
	return 0
}

// Methods whose arguments past the third name what they reach, with how
// many to describe: a Watermill router handler's publish topic is its
// fourth (AddHandler(name, subscribeTopic, subscriber, publishTopic, ...)).
var widerCalls = map[string]int{
	"github.com/ThreeDotsLabs/watermill/message.Router.AddHandler": 4,
}

var chiRender = map[string]bool{
	"JSON": true, "Render": true, "Respond": true,
	"Bind": true, "Decode": true, "DecodeJSON": true,
}

// Placeholder stands for text the code does not fix inside a string.
const Placeholder = "\x00"

// value is what a string variable holds at a point of the program: the
// texts it may hold, one per path that reaches the point (Placeholder where
// the code does not fix the text), or nothing known.
type value struct {
	texts []string
	known bool
}

var unknown = value{}

// paths is how many texts a value keeps before they are folded into one.
const paths = 16

func known(texts ...string) value {
	seen, out := map[string]bool{}, []string{}
	for _, t := range texts {
		if !seen[t] {
			seen[t] = true
			out = append(out, t)
		}
	}
	sort.Strings(out)
	if len(out) > paths {
		out = []string{fold(out)}
	}
	return value{out, true}
}

// fold is one text for many: their common start and end around a
// Placeholder.
func fold(texts []string) string {
	first := texts[0]
	i, j := len(first), len(first)
	for _, t := range texts[1:] {
		k := 0
		for k < i && k < len(t) && first[k] == t[k] {
			k++
		}
		i = k
		k = 0
		for k < j && k < len(t) && first[len(first)-1-k] == t[len(t)-1-k] {
			k++
		}
		j = k
	}
	if i+j > len(first) {
		j = len(first) - i
	}
	return first[:i] + Placeholder + first[len(first)-j:]
}

// join is the value a variable holds where two paths meet.
func join(a, b value) value {
	if !a.known || !b.known {
		return unknown
	}
	return known(append(append([]string{}, a.texts...), b.texts...)...)
}

// concat is the value of a + b, each text of one followed by each of the
// other.
// joinedPath is the value of path.Join(args...): each combination of the
// elements' texts joined and cleaned as path.Join does, with Placeholder for
// an element not known; unknown when no element is known.
func joinedPath(args []ast.Expr, info *types.Info, variable func(*ast.Ident) (value, bool), depth int) value {
	combos := [][]string{{}}
	anyKnown := false
	for _, arg := range args {
		v := valueOf(arg, info, variable, depth+1)
		texts := []string{Placeholder}
		if v.known {
			texts, anyKnown = v.texts, true
		}
		var next [][]string
		for _, c := range combos {
			for _, t := range texts {
				if len(next) >= paths {
					return unknown
				}
				next = append(next, append(append([]string{}, c...), t))
			}
		}
		combos = next
	}
	if !anyKnown {
		return unknown
	}
	out := []string{}
	for _, c := range combos {
		out = append(out, pathpkg.Join(c...))
	}
	return known(out...)
}

// sprintfValue is the text fmt.Sprintf(format, args...) gives for each
// path's format and arguments: a verb's argument is its string text (or a
// constant's printed value), quoted for %q, and Placeholder when not known.
// Unknown when the format is not known, uses explicit argument indexes or
// has more verbs than arguments.
func sprintfValue(args []ast.Expr, info *types.Info, variable func(*ast.Ident) (value, bool), depth int) value {
	format := valueOf(args[0], info, variable, depth+1)
	if !format.known {
		return unknown
	}
	argument := func(e ast.Expr, verb byte) []string {
		if c := info.Types[e].Value; c != nil && c.Kind() != constant.String {
			return []string{c.ExactString()}
		}
		v := valueOf(e, info, variable, depth+1)
		if !v.known {
			return []string{Placeholder}
		}
		if verb == 'q' {
			out := []string{}
			for _, t := range v.texts {
				out = append(out, strconv.Quote(t))
			}
			return out
		}
		return v.texts
	}
	out := []string{}
	for _, f := range format.texts {
		combos := []string{""}
		next, ok := 1, true
		for i := 0; i < len(f) && ok; i++ {
			if f[i] != '%' {
				for k := range combos {
					combos[k] += f[i : i+1]
				}
				continue
			}
			j := i + 1
			for j < len(f) && strings.IndexByte("+-# 0123456789.", f[j]) >= 0 {
				j++
			}
			if j >= len(f) || f[j] == '[' || f[j] == '*' {
				ok = false
				break
			}
			if f[j] == '%' {
				for k := range combos {
					combos[k] += "%"
				}
				i = j
				continue
			}
			if next >= len(args) {
				ok = false
				break
			}
			texts := argument(args[next], f[j])
			next++
			var grown []string
			for _, c := range combos {
				for _, t := range texts {
					grown = append(grown, c+t)
				}
			}
			if len(grown) > paths {
				ok = false
				break
			}
			combos = grown
			i = j
		}
		if !ok {
			return unknown
		}
		out = append(out, combos...)
	}
	return known(out...)
}

func concat(a, b value) value {
	out := []string{}
	for _, x := range a.texts {
		for _, y := range b.texts {
			out = append(out, x+y)
		}
	}
	return known(out...)
}

type state map[*types.Var]value

func (s state) copy() state {
	out := state{}
	for k, v := range s {
		out[k] = v
	}
	return out
}

// merge joins the states of the paths that reach one point.
func merge(states []state) state {
	if len(states) == 0 {
		return nil // no path reaches it
	}
	out := states[0].copy()
	for _, other := range states[1:] {
		for k, v := range out {
			if w, ok := other[k]; ok {
				out[k] = join(v, w)
			} else {
				out[k] = unknown
			}
		}
		for k := range other {
			if _, ok := out[k]; !ok {
				out[k] = unknown
			}
		}
	}
	return out
}

// flow follows the string values of a function's local variables through
// its statements, in order (constant propagation): an assignment sets a
// value, += appends to it, the branches of an if or switch are joined, and
// a variable assigned in a loop body is not known in or after the loop. A
// variable whose address is taken, that a func literal assigns, or that a
// function with goto or labels holds, is never known. A func literal starts
// from the values its enclosing function has where the literal is, of the
// variables written only once (their declaration): those hold that value
// whenever the literal runs. It records the value each use of a variable
// reads.
type flow struct {
	info    *types.Info
	escaped map[*types.Var]bool
	writes  map[*types.Var]int
	uses    map[*ast.Ident]value
	fixed   map[*types.Var]string // see packageValues
}

// packageValues maps each package variable whose initializer is a constant
// string to that string, when nothing else can change it: no assignment,
// ++/--, range or address-of (other than as a keyed element of a composite
// literal) in the package touches it, and it is
// unexported (or the package is main, which nothing imports).
func packageValues(files []*ast.File, info *types.Info, pkg *types.Package) map[*types.Var]string {
	found := map[*types.Var]string{}
	for _, file := range files {
		for _, decl := range file.Decls {
			gen, ok := decl.(*ast.GenDecl)
			if !ok || gen.Tok != token.VAR {
				continue
			}
			for _, spec := range gen.Specs {
				vs := spec.(*ast.ValueSpec)
				if len(vs.Values) != len(vs.Names) {
					continue
				}
				for i, id := range vs.Names {
					v, ok := info.Defs[id].(*types.Var)
					if !ok || (id.IsExported() && pkg.Name() != "main") {
						continue
					}
					if c := info.Types[vs.Values[i]].Value; c != nil && c.Kind() == constant.String {
						found[v] = constant.StringVal(c)
					}
				}
			}
		}
	}
	drop := func(e ast.Expr) {
		if id, ok := ast.Unparen(e).(*ast.Ident); ok {
			if v, ok := info.Uses[id].(*types.Var); ok {
				delete(found, v)
			}
		}
	}
	stored := map[*ast.UnaryExpr]bool{}
	for _, file := range files {
		ast.Inspect(file, func(n ast.Node) bool {
			switch n := n.(type) {
			case *ast.CompositeLit:
				// &x as a keyed element, as for locals (see newFlow).
				for _, e := range n.Elts {
					if kv, ok := e.(*ast.KeyValueExpr); ok {
						if unary, ok := kv.Value.(*ast.UnaryExpr); ok && unary.Op == token.AND {
							stored[unary] = true
						}
					}
				}
			case *ast.AssignStmt:
				for _, left := range n.Lhs {
					drop(left)
				}
			case *ast.IncDecStmt:
				drop(n.X)
			case *ast.RangeStmt:
				drop(n.Key)
				drop(n.Value)
			case *ast.UnaryExpr:
				if n.Op == token.AND && !stored[n] {
					drop(n.X)
				}
			}
			return true
		})
	}
	return found
}

// fixedFields maps each struct field fieldValues fixes to its string.
var fixedFields = map[*types.Var]string{}

// fieldValues adds to fixedFields each unexported struct field of a package
// (any field in package main, which nothing imports) that every write in
// the package sets to one constant string: keyed and positional elements
// of the struct's composite literals and assignments to x.field. A value is
// a constant expression, a package variable packageValues fixes, or a local
// variable assigned once from such a value (exchange := names.Orders;
// &Producer{exchange: exchange}). A field whose address is taken, that is
// incremented or a range variable, or is written any other way, is not
// fixed; nor is one never written.
func fieldValues(files []*ast.File, info *types.Info, pkg *types.Package, fixed map[*types.Var]string) {
	writes := map[*types.Var][]value{}
	dropped := map[*types.Var]bool{}
	field := func(e ast.Expr) *types.Var {
		selector, ok := ast.Unparen(e).(*ast.SelectorExpr)
		if !ok {
			return nil
		}
		selection := info.Selections[selector]
		if selection == nil || selection.Kind() != types.FieldVal {
			return nil
		}
		v, _ := selection.Obj().(*types.Var)
		return v
	}
	for _, file := range files {
		locals := onceAssigned(file, info)
		var variable func(*ast.Ident) (value, bool)
		depth := 0
		variable = func(id *ast.Ident) (value, bool) {
			v, ok := info.Uses[id].(*types.Var)
			if !ok {
				return unknown, false
			}
			if text, ok := fixed[v]; ok {
				return known(text), true
			}
			right, ok := locals[v]
			if !ok || depth > 8 {
				return unknown, false
			}
			depth++
			val := valueOf(right, info, variable, 0)
			depth--
			return val, val.known
		}
		eval := func(e ast.Expr) value {
			return valueOf(e, info, variable, 0)
		}
		ast.Inspect(file, func(n ast.Node) bool {
			switch n := n.(type) {
			case *ast.CompositeLit:
				t := info.TypeOf(n)
				if t == nil {
					return true
				}
				st, ok := t.Underlying().(*types.Struct)
				if !ok {
					return true
				}
				for i, e := range n.Elts {
					if kv, ok := e.(*ast.KeyValueExpr); ok {
						if key, ok := kv.Key.(*ast.Ident); ok {
							if v, ok := info.Uses[key].(*types.Var); ok && v.IsField() {
								writes[v] = append(writes[v], eval(kv.Value))
							}
						}
					} else if i < st.NumFields() {
						writes[st.Field(i)] = append(writes[st.Field(i)], eval(e))
					}
				}
			case *ast.AssignStmt:
				for i, left := range n.Lhs {
					v := field(left)
					if v == nil {
						continue
					}
					if n.Tok != token.ASSIGN || len(n.Lhs) != len(n.Rhs) {
						dropped[v] = true
						continue
					}
					writes[v] = append(writes[v], eval(n.Rhs[i]))
				}
			case *ast.IncDecStmt:
				if v := field(n.X); v != nil {
					dropped[v] = true
				}
			case *ast.RangeStmt:
				for _, e := range []ast.Expr{n.Key, n.Value} {
					if v := field(e); v != nil {
						dropped[v] = true
					}
				}
			case *ast.UnaryExpr:
				if n.Op == token.AND {
					if v := field(n.X); v != nil {
						dropped[v] = true
					}
				}
			}
			return true
		})
	}
	for v, values := range writes {
		if dropped[v] || v.Pkg() != pkg || (v.Exported() && pkg.Name() != "main") {
			continue
		}
		if b, ok := v.Type().Underlying().(*types.Basic); !ok || b.Info()&types.IsString == 0 {
			continue
		}
		text, same := "", true
		for i, val := range values {
			if !val.known || len(val.texts) != 1 || strings.Contains(val.texts[0], Placeholder) {
				same = false
				break
			}
			if i == 0 {
				text = val.texts[0]
			} else if val.texts[0] != text {
				same = false
				break
			}
		}
		if same && len(values) > 0 {
			fixedFields[v] = text
		}
	}
}

// returned maps each method of a concrete type whose body is one return of
// one expression, with no parameters, to that expression and its package's
// type information: an accessor (func (c *Consumer) Queue() string {
// return c.queue }) gives what the expression gives.
type returnedExpr struct {
	expr ast.Expr
	info *types.Info
}

var returned = map[*types.Func]returnedExpr{}

func returningMethods(files []*ast.File, info *types.Info) {
	for _, file := range files {
		for _, decl := range file.Decls {
			fn, ok := decl.(*ast.FuncDecl)
			if !ok || fn.Body == nil || fn.Type.Params.NumFields() != 0 || len(fn.Body.List) != 1 {
				continue
			}
			ret, ok := fn.Body.List[0].(*ast.ReturnStmt)
			if !ok || len(ret.Results) != 1 {
				continue
			}
			if obj, ok := info.Defs[fn.Name].(*types.Func); ok {
				returned[obj] = returnedExpr{ret.Results[0], info}
			}
		}
	}
}

// returnedFunc is the function or concrete type's method a call with no
// arguments runs, when its one statement is a return (returningMethods).
func returnedFunc(call *ast.CallExpr, info *types.Info) *types.Func {
	if len(call.Args) != 0 {
		return nil
	}
	var fn *types.Func
	switch callee := ast.Unparen(call.Fun).(type) {
	case *ast.Ident:
		fn, _ = info.Uses[callee].(*types.Func)
	case *ast.SelectorExpr:
		if selection := info.Selections[callee]; selection != nil {
			if selection.Kind() != types.MethodVal || types.IsInterface(selection.Recv()) {
				return nil
			}
			fn, _ = selection.Obj().(*types.Func)
		} else {
			fn, _ = info.Uses[callee.Sel].(*types.Func)
		}
	}
	if fn == nil {
		return nil
	}
	if _, ok := returned[fn.Origin()]; !ok {
		return nil
	}
	return fn.Origin()
}

// stringFunction is a module function or method with one string result:
// the expressions its return statements give, and its parameters. Calling
// it gives what those expressions give with each parameter bound to the
// call's argument (base + res for BaseUri("/s") gives "<unknown>/s").
type stringFunction struct {
	results []ast.Expr
	params  []*types.Var
	info    *types.Info
}

// Keyed by the function's full name: a package another package imports is
// type-checked again for it, so its *types.Func differs from the unit's.
var stringFunctions_ = map[string]stringFunction{}

// stringFunctions records the module's functions and methods whose one
// result is a string, that are not variadic, and whose body writes no
// parameter and takes no parameter's address: a parameter holds the
// argument the call passes wherever a return reads it.
func stringFunctions(files []*ast.File, info *types.Info) {
	for _, file := range files {
		for _, decl := range file.Decls {
			fn, ok := decl.(*ast.FuncDecl)
			if !ok || fn.Body == nil || fn.Type.Results == nil || fn.Type.Results.NumFields() != 1 {
				continue
			}
			obj, ok := info.Defs[fn.Name].(*types.Func)
			if !ok {
				continue
			}
			sig, ok := obj.Type().(*types.Signature)
			if !ok || sig.Variadic() || sig.Results().Len() != 1 {
				continue
			}
			if b, ok := sig.Results().At(0).Type().(*types.Basic); !ok || b.Kind() != types.String {
				continue
			}
			params := []*types.Var{}
			bound := map[*types.Var]bool{}
			for i := 0; i < sig.Params().Len(); i++ {
				params = append(params, sig.Params().At(i))
				bound[sig.Params().At(i)] = true
			}
			written := false
			results := []ast.Expr{}
			ast.Inspect(fn.Body, func(n ast.Node) bool {
				switch n := n.(type) {
				case *ast.FuncLit:
					return false
				case *ast.ReturnStmt:
					if len(n.Results) == 1 {
						results = append(results, n.Results[0])
					} else {
						written = true // a bare return of a named result
					}
				case *ast.AssignStmt:
					for _, left := range n.Lhs {
						if id, ok := left.(*ast.Ident); ok {
							if v, ok := info.Uses[id].(*types.Var); ok && bound[v] {
								written = true
							}
						}
					}
				case *ast.IncDecStmt:
					if id, ok := n.X.(*ast.Ident); ok {
						if v, ok := info.Uses[id].(*types.Var); ok && bound[v] {
							written = true
						}
					}
				case *ast.UnaryExpr:
					if id, ok := ast.Unparen(n.X).(*ast.Ident); ok && n.Op == token.AND {
						if v, ok := info.Uses[id].(*types.Var); ok && bound[v] {
							written = true
						}
					}
				}
				return true
			})
			if written || len(results) == 0 {
				continue
			}
			stringFunctions_[obj.FullName()] = stringFunction{results, params, info}
		}
	}
}

// funcName is fn's full name, "" for none.
func funcName(fn *types.Func) string {
	if fn == nil {
		return ""
	}
	return fn.Origin().FullName()
}

// callValue is what a call of a stringFunction gives: each return's value
// with the parameters bound to the arguments' values, text the code does
// not fix written as Placeholder. Unknown when no return fixes any text.
func callValue(fn stringFunction, args []ast.Expr, info *types.Info, variable func(*ast.Ident) (value, bool), depth int) value {
	if len(args) != len(fn.params) {
		return unknown
	}
	bound := map[*types.Var]value{}
	for i, arg := range args {
		bound[fn.params[i]] = valueOf(arg, info, variable, depth+1)
	}
	inner := func(id *ast.Ident) (value, bool) {
		if v, ok := fn.info.Uses[id].(*types.Var); ok {
			if val, ok := bound[v]; ok {
				return val, val.known
			}
		}
		return unknown, false
	}
	texts := []string{}
	fixed := false
	for _, r := range fn.results {
		val := valueOf(r, fn.info, inner, depth+1)
		if !val.known {
			texts = append(texts, Placeholder)
			continue
		}
		for _, t := range val.texts {
			if t != Placeholder {
				fixed = true
			}
		}
		texts = append(texts, val.texts...)
	}
	if !fixed {
		return unknown
	}
	// The conditions choosing a return are not followed, so several returns
	// are one text: what they all start and end with around a Placeholder
	// (res or base + res is Placeholder + res).
	if out := known(texts...); len(out.texts) == 1 {
		return out
	}
	folded := fold(texts)
	for strings.Contains(folded, Placeholder+Placeholder) {
		folded = strings.ReplaceAll(folded, Placeholder+Placeholder, Placeholder)
	}
	if folded == Placeholder {
		return unknown
	}
	return known(folded)
}

// constantStrings is the elements of a []string composite literal whose
// every element is a constant string, in order.
func constantStrings(e ast.Expr, info *types.Info) ([]string, bool) {
	literal, ok := ast.Unparen(e).(*ast.CompositeLit)
	if !ok {
		return nil, false
	}
	t := info.TypeOf(literal)
	if t == nil || len(literal.Elts) == 0 {
		return nil, false
	}
	slice, ok := t.Underlying().(*types.Slice)
	if !ok {
		return nil, false
	}
	if b, ok := slice.Elem().Underlying().(*types.Basic); !ok || b.Info()&types.IsString == 0 {
		return nil, false
	}
	items := []string{}
	for _, element := range literal.Elts {
		c := info.Types[element].Value
		if c == nil || c.Kind() != constant.String {
			return nil, false
		}
		items = append(items, constant.StringVal(c))
	}
	return items, true
}

// returningAccessor is the method a call x.M() runs when M is a method of
// the module's concrete type (returningMethods) returning a string or a
// []string: a call through an interface could run any implementation, and
// is not one.
func returningAccessor(call *ast.CallExpr, info *types.Info) *types.Func {
	selector, ok := ast.Unparen(call.Fun).(*ast.SelectorExpr)
	if !ok || len(call.Args) != 0 {
		return nil
	}
	selection := info.Selections[selector]
	if selection == nil || selection.Kind() != types.MethodVal || types.IsInterface(selection.Recv()) {
		return nil
	}
	fn, ok := selection.Obj().(*types.Func)
	if !ok {
		return nil
	}
	fn = fn.Origin()
	if _, ok := returned[fn]; !ok {
		return nil
	}
	results := fn.Type().(*types.Signature).Results()
	if results.Len() != 1 {
		return nil
	}
	t := results.At(0).Type().Underlying()
	if s, ok := t.(*types.Slice); ok {
		t = s.Elem().Underlying()
	}
	if b, ok := t.(*types.Basic); !ok || b.Info()&types.IsString == 0 {
		return nil
	}
	return fn
}

// writtenOnce is a variable's one write in the module: its declaration
// or one plain assignment of one value, and the file's types to read it.
type writtenOnce struct {
	value ast.Expr
	info  *types.Info
}

// onceWritten maps each variable of the module (package variables and
// locals, not struct fields) that the module writes exactly once, by its
// declaration or one plain assignment of one value, to that value. A
// variable whose address is taken, or that a range or ++ writes, is left
// out.
func onceWritten(sources []environmentSource) map[*types.Var]writtenOnce {
	count := map[*types.Var]int{}
	values := map[*types.Var]writtenOnce{}
	for _, source := range sources {
		info := source.info
		variable := func(id *ast.Ident) *types.Var {
			obj := info.Defs[id]
			if obj == nil {
				obj = info.Uses[id]
			}
			v, ok := obj.(*types.Var)
			if !ok || v.IsField() || v.Pkg() == nil {
				return nil
			}
			return v
		}
		target := func(e ast.Expr) *types.Var {
			switch x := ast.Unparen(e).(type) {
			case *ast.Ident:
				return variable(x)
			case *ast.SelectorExpr:
				if info.Selections[x] == nil {
					return variable(x.Sel)
				}
			}
			return nil
		}
		for _, file := range source.files {
			ast.Inspect(file, func(n ast.Node) bool {
				switch n := n.(type) {
				case *ast.AssignStmt:
					for i, left := range n.Lhs {
						v := target(left)
						if v == nil {
							continue
						}
						count[v]++
						if len(n.Lhs) == len(n.Rhs) && (n.Tok == token.DEFINE || n.Tok == token.ASSIGN) {
							values[v] = writtenOnce{n.Rhs[i], info}
						} else {
							count[v]++
						}
					}
				case *ast.ValueSpec:
					for i, id := range n.Names {
						v := variable(id)
						if v == nil {
							continue
						}
						count[v]++
						if len(n.Values) == len(n.Names) {
							values[v] = writtenOnce{n.Values[i], info}
						} else if len(n.Values) != 0 {
							count[v]++
						}
					}
				case *ast.IncDecStmt:
					if v := target(n.X); v != nil {
						count[v] += 2
					}
				case *ast.RangeStmt:
					for _, e := range []ast.Expr{n.Key, n.Value} {
						if e != nil {
							if v := target(e); v != nil {
								count[v] += 2
							}
						}
					}
				case *ast.UnaryExpr:
					if n.Op == token.AND {
						if v := target(n.X); v != nil {
							count[v] += 2
						}
					}
				}
				return true
			})
		}
	}
	for v := range values {
		if count[v] != 1 {
			delete(values, v)
		}
	}
	return values
}

// heldFunction is the module function an expression comes down to through
// variables the module writes once (onceWritten): a function named as a
// value (reqSignedIn := middleware.ReqSignedIn), a conversion of one to a
// func type, or the function a call calls when it is given no function
// value (a factory making the handler: authorize := ac.Middleware(x);
// authorize(eval)). Nil when the chain reaches anything else, or a call
// given a function value (a wrapper: what runs is not known).
func heldFunction(e ast.Expr, info *types.Info, held map[*types.Var]writtenOnce, depth int) *types.Func {
	if depth > 6 {
		return nil
	}
	var obj types.Object
	switch x := ast.Unparen(e).(type) {
	case *ast.Ident:
		obj = info.Uses[x]
	case *ast.SelectorExpr:
		if selection := info.Selections[x]; selection != nil {
			if selection.Kind() == types.FieldVal {
				return nil
			}
			obj = selection.Obj()
		} else {
			obj = info.Uses[x.Sel]
		}
	case *ast.CallExpr:
		if tv, ok := info.Types[x.Fun]; ok && tv.IsType() {
			if _, ok := tv.Type.Underlying().(*types.Signature); ok && len(x.Args) == 1 {
				return heldFunction(x.Args[0], info, held, depth+1)
			}
			return nil
		}
		for _, inner := range x.Args {
			if t := info.TypeOf(inner); t != nil {
				if _, ok := t.Underlying().(*types.Signature); ok {
					return nil
				}
			}
		}
		return heldFunction(x.Fun, info, held, depth+1)
	}
	switch o := obj.(type) {
	case *types.Func:
		return o
	case *types.Var:
		if w, ok := held[o]; ok {
			return heldFunction(w.value, w.info, held, depth+1)
		}
	}
	return nil
}

// onceAssigned maps each local variable of a file that is written exactly
// once, by its declaration or one plain assignment of one value, to that
// value. A variable whose address is taken is left out.
func onceAssigned(file *ast.File, info *types.Info) map[*types.Var]ast.Expr {
	count := map[*types.Var]int{}
	values := map[*types.Var]ast.Expr{}
	local := func(id *ast.Ident) *types.Var {
		obj := info.Defs[id]
		if obj == nil {
			obj = info.Uses[id]
		}
		v, ok := obj.(*types.Var)
		if !ok || v.IsField() || v.Pkg() == nil || v.Parent() == nil || v.Parent() == v.Pkg().Scope() {
			return nil
		}
		return v
	}
	ast.Inspect(file, func(n ast.Node) bool {
		switch n := n.(type) {
		case *ast.AssignStmt:
			for i, left := range n.Lhs {
				id, ok := left.(*ast.Ident)
				if !ok {
					continue
				}
				v := local(id)
				if v == nil {
					continue
				}
				count[v]++
				if len(n.Lhs) == len(n.Rhs) && (n.Tok == token.DEFINE || n.Tok == token.ASSIGN) {
					values[v] = n.Rhs[i]
				} else {
					count[v]++
				}
			}
		case *ast.ValueSpec:
			for i, id := range n.Names {
				v := local(id)
				if v == nil {
					continue
				}
				count[v]++
				if len(n.Values) == len(n.Names) {
					values[v] = n.Values[i]
				} else if len(n.Values) != 0 {
					count[v]++
				}
			}
		case *ast.IncDecStmt, *ast.RangeStmt:
			var exprs []ast.Expr
			if inc, ok := n.(*ast.IncDecStmt); ok {
				exprs = []ast.Expr{inc.X}
			} else {
				r := n.(*ast.RangeStmt)
				exprs = []ast.Expr{r.Key, r.Value}
			}
			for _, e := range exprs {
				if id, ok := e.(*ast.Ident); ok {
					if v := local(id); v != nil {
						count[v] += 2
					}
				}
			}
		case *ast.UnaryExpr:
			if id, ok := ast.Unparen(n.X).(*ast.Ident); ok && n.Op == token.AND {
				if v := local(id); v != nil {
					count[v] += 2
				}
			}
		}
		return true
	})
	for v := range values {
		if count[v] != 1 {
			delete(values, v)
		}
	}
	return values
}

// packageValue is the value of a package variable packageValues fixes.
func (f *flow) packageValue(id *ast.Ident) (value, bool) {
	if v, ok := f.info.Uses[id].(*types.Var); ok {
		if text, ok := f.fixed[v]; ok {
			return known(text), true
		}
	}
	return unknown, false
}

func newFlow(file *ast.File, info *types.Info) *flow {
	f := &flow{info: info, escaped: map[*types.Var]bool{}, writes: map[*types.Var]int{}, uses: map[*ast.Ident]value{}}
	written := func(e ast.Expr) {
		if id, ok := e.(*ast.Ident); ok {
			if v := f.local(id); v != nil {
				f.writes[v]++
			}
		}
	}
	// Variables a func literal assigns, or whose address is taken other
	// than as a keyed element of a composite literal
	// (kafka.TopicPartition{Topic: &topic}, read as topic's value there).
	stored := map[*ast.UnaryExpr]bool{}
	var visit func(node ast.Node, inside []*ast.FuncLit)
	visit = func(node ast.Node, inside []*ast.FuncLit) {
		ast.Inspect(node, func(n ast.Node) bool {
			switch n := n.(type) {
			case *ast.CompositeLit:
				for _, e := range n.Elts {
					if kv, ok := e.(*ast.KeyValueExpr); ok {
						if unary, ok := kv.Value.(*ast.UnaryExpr); ok && unary.Op == token.AND {
							stored[unary] = true
						}
					}
				}
			case *ast.FuncLit:
				if n != node {
					visit(n.Body, append(inside, n))
					return false
				}
			case *ast.UnaryExpr:
				if id, ok := ast.Unparen(n.X).(*ast.Ident); ok && n.Op == token.AND && !stored[n] {
					if v := f.local(id); v != nil {
						f.escaped[v] = true
					}
				}
			case *ast.ValueSpec:
				for _, id := range n.Names {
					written(id)
				}
			case *ast.RangeStmt:
				written(n.Key)
				written(n.Value)
			case *ast.IncDecStmt:
				written(n.X)
			case *ast.AssignStmt:
				for _, left := range n.Lhs {
					written(left)
				}
				if len(inside) > 0 {
					literal := inside[len(inside)-1]
					for _, left := range n.Lhs {
						if id, ok := left.(*ast.Ident); ok {
							if v := f.local(id); v != nil && !(literal.Pos() <= v.Pos() && v.Pos() < literal.End()) {
								f.escaped[v] = true
							}
						}
					}
				}
			}
			return true
		})
	}
	visit(file, nil)
	return f
}

// local is the local variable an identifier names, or nil.
func (f *flow) local(id *ast.Ident) *types.Var {
	obj := f.info.Defs[id]
	if obj == nil {
		obj = f.info.Uses[id]
	}
	v, ok := obj.(*types.Var)
	if !ok || v.IsField() || v.Pkg() == nil || v.Parent() == nil || v.Parent() == v.Pkg().Scope() {
		return nil
	}
	return v
}

// captured is the part of a state a func literal starts from: the known
// values of variables written once.
func (f *flow) captured(st state) state {
	out := state{}
	for v, val := range st {
		if val.known && f.writes[v] == 1 && !f.escaped[v] {
			out[v] = val
		}
	}
	return out
}

// function follows one function body from the values it captures.
func (f *flow) function(body *ast.BlockStmt, captured state) {
	if body == nil {
		return
	}
	jumps := false
	ast.Inspect(body, func(n ast.Node) bool {
		switch n := n.(type) {
		case *ast.FuncLit:
			return false
		case *ast.LabeledStmt:
			jumps = true
		case *ast.BranchStmt:
			if n.Tok == token.GOTO {
				jumps = true
			}
		}
		return true
	})
	if jumps {
		f.expressions(body, captured) // every other variable stays unknown
		return
	}
	f.block(body.List, captured.copy())
}

// expressions records the uses in a node with no variable known, and
// follows the func literals in it.
func (f *flow) expressions(node ast.Node, st state) {
	if node == nil {
		return
	}
	ast.Inspect(node, func(n ast.Node) bool {
		switch n := n.(type) {
		case *ast.FuncLit:
			f.function(n.Body, f.captured(st))
			return false
		case *ast.Ident:
			if v := f.local(n); v != nil && f.info.Uses[n] != nil {
				if val, ok := st[v]; ok && !f.escaped[v] {
					f.uses[n] = val
				}
			}
		}
		return true
	})
}

// eval is the string value of an expression in a state.
func (f *flow) eval(e ast.Expr, st state) value {
	return valueOf(e, f.info, func(id *ast.Ident) (value, bool) {
		v := f.local(id)
		if v == nil {
			return f.packageValue(id)
		}
		if f.escaped[v] {
			return unknown, false
		}
		val, ok := st[v]
		return val, ok && val.known
	}, 0)
}

func (f *flow) assigned(nodes ...ast.Node) map[*types.Var]bool {
	found := map[*types.Var]bool{}
	for _, node := range nodes {
		if node == nil {
			continue
		}
		ast.Inspect(node, func(n ast.Node) bool {
			switch n := n.(type) {
			case *ast.FuncLit:
				return false
			case *ast.AssignStmt:
				for _, left := range n.Lhs {
					if id, ok := left.(*ast.Ident); ok {
						if v := f.local(id); v != nil {
							found[v] = true
						}
					}
				}
			case *ast.RangeStmt:
				for _, e := range []ast.Expr{n.Key, n.Value} {
					if id, ok := e.(*ast.Ident); ok {
						if v := f.local(id); v != nil {
							found[v] = true
						}
					}
				}
			case *ast.IncDecStmt:
				if id, ok := n.X.(*ast.Ident); ok {
					if v := f.local(id); v != nil {
						found[v] = true
					}
				}
			}
			return true
		})
	}
	return found
}

// block follows a statement list from a state; it returns the state at its
// end, or nil when no path gets there (return, break, continue, panic).
func (f *flow) block(list []ast.Stmt, st state) state {
	for _, stmt := range list {
		if st == nil {
			return nil
		}
		st = f.statement(stmt, st)
	}
	return st
}

func (f *flow) statement(stmt ast.Stmt, st state) state {
	switch s := stmt.(type) {
	case *ast.AssignStmt:
		for _, right := range s.Rhs {
			f.expressions(right, st)
		}
		values := make([]value, len(s.Lhs))
		for i, left := range s.Lhs {
			id, ok := left.(*ast.Ident)
			if !ok {
				f.expressions(left, st)
				continue
			}
			switch {
			case len(s.Lhs) == len(s.Rhs) && (s.Tok == token.ASSIGN || s.Tok == token.DEFINE):
				values[i] = f.eval(s.Rhs[i], st)
			case s.Tok == token.ADD_ASSIGN && len(s.Rhs) == 1:
				if v := f.local(id); v != nil && st[v].known {
					f.uses[id] = st[v]
					right := f.eval(s.Rhs[0], st)
					if !right.known {
						right = known(Placeholder)
					}
					values[i] = concat(st[v], right)
				}
			}
		}
		for i, left := range s.Lhs {
			if id, ok := left.(*ast.Ident); ok {
				if v := f.local(id); v != nil {
					st[v] = values[i]
				}
			}
		}
		return st
	case *ast.DeclStmt:
		gen, ok := s.Decl.(*ast.GenDecl)
		if !ok || gen.Tok != token.VAR {
			f.expressions(s, st)
			return st
		}
		for _, spec := range gen.Specs {
			spec := spec.(*ast.ValueSpec)
			for _, e := range spec.Values {
				f.expressions(e, st)
			}
			for i, id := range spec.Names {
				v := f.local(id)
				if v == nil {
					continue
				}
				switch {
				case len(spec.Values) == len(spec.Names):
					st[v] = f.eval(spec.Values[i], st)
				case len(spec.Values) == 0:
					if b, ok := v.Type().Underlying().(*types.Basic); ok && b.Info()&types.IsString != 0 {
						st[v] = known("") // a string's zero value
					} else {
						st[v] = unknown
					}
				default:
					st[v] = unknown
				}
			}
		}
		return st
	case *ast.ExprStmt:
		f.expressions(s, st)
		if call, ok := s.X.(*ast.CallExpr); ok {
			if id, ok := call.Fun.(*ast.Ident); ok && id.Name == "panic" && f.info.Uses[id] == types.Universe.Lookup("panic") {
				return nil
			}
		}
		return st
	case *ast.ReturnStmt:
		f.expressions(s, st)
		return nil
	case *ast.BranchStmt:
		return nil // the path continues after its loop or switch, already joined
	case *ast.BlockStmt:
		return f.block(s.List, st)
	case *ast.IfStmt:
		if s.Init != nil {
			st = f.statement(s.Init, st)
			if st == nil {
				return nil
			}
		}
		f.expressions(s.Cond, st)
		paths := []state{}
		if then := f.block(s.Body.List, st.copy()); then != nil {
			paths = append(paths, then)
		}
		if s.Else != nil {
			if other := f.statement(s.Else, st.copy()); other != nil {
				paths = append(paths, other)
			}
		} else {
			paths = append(paths, st)
		}
		return merge(paths)
	case *ast.SwitchStmt, *ast.TypeSwitchStmt, *ast.SelectStmt:
		var init ast.Stmt
		var body *ast.BlockStmt
		var tag ast.Node
		switch s := s.(type) {
		case *ast.SwitchStmt:
			init, body, tag = s.Init, s.Body, s.Tag
		case *ast.TypeSwitchStmt:
			init, body, tag = s.Init, s.Body, s.Assign
		case *ast.SelectStmt:
			body = s.Body
		}
		if init != nil {
			st = f.statement(init, st)
			if st == nil {
				return nil
			}
		}
		f.expressions(tag, st)
		paths, all := []state{}, false
		for _, clause := range body.List {
			var list []ast.Stmt
			switch c := clause.(type) {
			case *ast.CaseClause:
				for _, e := range c.List {
					f.expressions(e, st)
				}
				list, all = c.Body, all || c.List == nil
			case *ast.CommClause:
				f.expressions(c.Comm, st)
				list, all = c.Body, all || c.Comm == nil
			}
			end := f.block(list, st.copy())
			if end != nil {
				paths = append(paths, end)
			}
			// A break leaves the switch from somewhere in the clause.
			if len(f.breaks(list)) > 0 {
				paths = append(paths, f.forget(st.copy(), list))
			}
		}
		if !all || len(paths) == 0 {
			paths = append(paths, st)
		}
		return merge(paths)
	case *ast.ForStmt, *ast.RangeStmt:
		changed := f.assigned(s)
		for v := range changed {
			st[v] = unknown
		}
		switch s := s.(type) {
		case *ast.ForStmt:
			if s.Init != nil {
				f.expressions(s.Init, st)
			}
			f.expressions(s.Cond, st)
			f.expressions(s.Post, st)
			f.block(s.Body.List, st.copy())
		case *ast.RangeStmt:
			f.expressions(s.X, st)
			f.block(s.Body.List, st.copy())
		}
		return st
	case *ast.DeferStmt, *ast.GoStmt, *ast.SendStmt, *ast.IncDecStmt, *ast.EmptyStmt:
		f.expressions(s, st)
		for v := range f.assigned(s) {
			st[v] = unknown
		}
		return st
	}
	f.expressions(stmt, st)
	for v := range f.assigned(stmt) {
		st[v] = unknown
	}
	return st
}

// breaks lists the break statements of a clause body that leave its switch.
func (f *flow) breaks(list []ast.Stmt) []*ast.BranchStmt {
	found := []*ast.BranchStmt{}
	for _, stmt := range list {
		ast.Inspect(stmt, func(n ast.Node) bool {
			switch n := n.(type) {
			case *ast.FuncLit, *ast.ForStmt, *ast.RangeStmt, *ast.SwitchStmt, *ast.TypeSwitchStmt, *ast.SelectStmt:
				return false
			case *ast.BranchStmt:
				if n.Tok == token.BREAK && n.Label == nil {
					found = append(found, n)
				}
			}
			return true
		})
	}
	return found
}

// forget is a state with every variable a statement list assigns unknown.
func (f *flow) forget(st state, list []ast.Stmt) state {
	for _, stmt := range list {
		for v := range f.assigned(stmt) {
			st[v] = unknown
		}
	}
	return st
}

// stringValue is the texts an argument may have: a constant expression's;
// those flow recorded for a variable; a + join of strings in which operands
// without a value are written as Placeholder (when at least one operand has
// one); or those of the one argument of sqlx's Rebind, which only rewrites
// bind markers.
func stringValue(arg ast.Expr, info *types.Info, f *flow) value {
	return valueOf(arg, info, func(id *ast.Ident) (value, bool) {
		if f.local(id) == nil {
			return f.packageValue(id)
		}
		val, ok := f.uses[id]
		return val, ok && val.known
	}, 0)
}

// stringPointerArgument is the argument of a call that only takes the
// address of a string (aws.String(s), proto.String(s), ptr.To(s)): a
// function of one string parameter whose one result is a *string. The
// pointer's target has the argument's value. Any other expression is
// returned as it is.
func stringPointerArgument(arg ast.Expr, info *types.Info) ast.Expr {
	call, ok := ast.Unparen(arg).(*ast.CallExpr)
	if !ok || len(call.Args) != 1 || call.Ellipsis.IsValid() {
		return arg
	}
	signature, ok := info.TypeOf(call.Fun).(*types.Signature)
	if !ok || signature.Params().Len() != 1 || signature.Results().Len() != 1 {
		return arg
	}
	str := types.Typ[types.String]
	pointer, ok := signature.Results().At(0).Type().(*types.Pointer)
	if !ok || !types.Identical(pointer.Elem(), str) || !types.Identical(signature.Params().At(0).Type(), str) {
		return arg
	}
	return call.Args[0]
}

func valueOf(arg ast.Expr, info *types.Info, variable func(*ast.Ident) (value, bool), depth int) value {
	if depth > 8 {
		return unknown
	}
	if c := info.Types[arg].Value; c != nil {
		if c.Kind() == constant.String {
			return known(constant.StringVal(c))
		}
		return unknown
	}
	switch e := ast.Unparen(arg).(type) {
	case *ast.Ident:
		val, ok := variable(e)
		if !ok {
			return unknown
		}
		return val
	case *ast.SelectorExpr:
		// A struct field every write sets to one string (fieldValues).
		if selection := info.Selections[e]; selection != nil && selection.Kind() == types.FieldVal {
			if v, ok := selection.Obj().(*types.Var); ok {
				if text, ok := fixedFields[v]; ok {
					return known(text)
				}
			}
			// A field of a struct parameter: what the module's calls of
			// the function give it (paramField).
			if id, ok := ast.Unparen(e.X).(*ast.Ident); ok && len(selection.Index()) == 1 {
				if p, ok := info.Uses[id].(*types.Var); ok {
					return paramField(p, selection.Obj().Name(), depth+1)
				}
			}
		}
		return unknown
	case *ast.BinaryExpr:
		if e.Op != token.ADD {
			return unknown
		}
		t := info.TypeOf(e)
		if t == nil {
			return unknown
		}
		if b, ok := t.Underlying().(*types.Basic); !ok || b.Info()&types.IsString == 0 {
			return unknown
		}
		left := valueOf(e.X, info, variable, depth+1)
		right := valueOf(e.Y, info, variable, depth+1)
		if !left.known && !right.known {
			return unknown
		}
		if !left.known {
			left = known(Placeholder)
		}
		if !right.known {
			right = known(Placeholder)
		}
		return concat(left, right)
	case *ast.CallExpr:
		// A module function or a method of a concrete type with one string
		// result (stringFunctions): its returns, with the parameters bound
		// to this call's arguments.
		var callee *types.Func
		switch fun := ast.Unparen(e.Fun).(type) {
		case *ast.Ident:
			callee, _ = info.Uses[fun].(*types.Func)
		case *ast.SelectorExpr:
			if selection := info.Selections[fun]; selection != nil {
				if selection.Kind() == types.MethodVal && !types.IsInterface(selection.Recv()) {
					callee, _ = selection.Obj().(*types.Func)
				}
			} else {
				callee, _ = info.Uses[fun.Sel].(*types.Func)
			}
		}
		if callee != nil && callee.Pkg() != nil && callee.Pkg().Path() == "fmt" && callee.Name() == "Sprintf" && len(e.Args) > 0 && !e.Ellipsis.IsValid() {
			// fmt.Sprintf of a known format: each verb's argument text,
			// Placeholder for one not known.
			return sprintfValue(e.Args, info, variable, depth)
		}
		if callee != nil && callee.Pkg() != nil && callee.Pkg().Path() == "path" && callee.Name() == "Join" && !e.Ellipsis.IsValid() {
			// path.Join of texts: Placeholder for an element not known,
			// when another is.
			return joinedPath(e.Args, info, variable, depth)
		}
		selector, ok := e.Fun.(*ast.SelectorExpr)
		if !ok {
			if fn, ok := stringFunctions_[funcName(callee)]; ok && callee != nil {
				return callValue(fn, e.Args, info, variable, depth)
			}
			return unknown
		}
		// An accessor of a concrete type (returningMethods): what its one
		// return gives, with no variable of the caller's known there.
		if selection := info.Selections[selector]; selection != nil && selection.Kind() == types.MethodVal && len(e.Args) == 0 {
			if fn, ok := selection.Obj().(*types.Func); ok && !types.IsInterface(selection.Recv()) {
				if r, ok := returned[fn]; ok {
					return valueOf(r.expr, r.info, func(*ast.Ident) (value, bool) { return unknown, false }, depth+1)
				}
			}
			return unknown
		}
		if fn, ok := stringFunctions_[funcName(callee)]; ok && callee != nil && len(e.Args) > 0 {
			return callValue(fn, e.Args, info, variable, depth)
		}
		if selector.Sel.Name != "Rebind" || len(e.Args) != 1 {
			return unknown
		}
		selection := info.Selections[selector]
		if selection == nil || selection.Obj().Pkg() == nil || !strings.HasPrefix(selection.Obj().Pkg().Path(), "github.com/jmoiron/sqlx") {
			return unknown
		}
		return valueOf(e.Args[0], info, variable, depth+1)
	}
	return unknown
}

// resultOf is the call a local variable is assigned from, and which of the
// call's results it holds.
type resultOf struct {
	call  *ast.CallExpr
	index int
}

// once maps each local variable of a file that is assigned exactly once,
// from a composite literal, to that literal; and each local assigned exactly
// once, from one result of a multi-value call, to that call. A variable
// whose address is taken (other than as a keyed element of a composite
// literal) is in neither.
func once(file ast.Node, info *types.Info) (map[*types.Var]*ast.CompositeLit, map[*types.Var]resultOf) {
	count := map[*types.Var]int{}
	literals := map[*types.Var]*ast.CompositeLit{}
	calls := map[*types.Var]resultOf{}
	escaped := map[*types.Var]bool{}
	stored := map[*ast.UnaryExpr]bool{}
	variable := func(id *ast.Ident) *types.Var {
		obj := info.Defs[id]
		if obj == nil {
			obj = info.Uses[id]
		}
		v, _ := obj.(*types.Var)
		return v
	}
	ast.Inspect(file, func(node ast.Node) bool {
		switch n := node.(type) {
		case *ast.AssignStmt:
			for i, left := range n.Lhs {
				id, ok := left.(*ast.Ident)
				if !ok {
					continue
				}
				v := variable(id)
				if v == nil {
					continue
				}
				count[v]++
				if n.Tok != token.ASSIGN && n.Tok != token.DEFINE {
					count[v]++
					continue
				}
				if len(n.Rhs) == len(n.Lhs) {
					if literal, ok := ast.Unparen(n.Rhs[i]).(*ast.CompositeLit); ok {
						literals[v] = literal
					}
				} else if call, ok := n.Rhs[0].(*ast.CallExpr); ok && len(n.Rhs) == 1 {
					calls[v] = resultOf{call, i}
				}
			}
		case *ast.ValueSpec:
			for i, id := range n.Names {
				v := variable(id)
				if v == nil {
					continue
				}
				count[v]++
				if len(n.Values) == len(n.Names) {
					if literal, ok := ast.Unparen(n.Values[i]).(*ast.CompositeLit); ok {
						literals[v] = literal
					}
				} else if len(n.Values) == 1 {
					if call, ok := n.Values[0].(*ast.CallExpr); ok {
						calls[v] = resultOf{call, i}
					}
				}
			}
		case *ast.RangeStmt:
			for _, e := range []ast.Expr{n.Key, n.Value} {
				if id, ok := e.(*ast.Ident); ok {
					if v := variable(id); v != nil {
						count[v] += 2
					}
				}
			}
		case *ast.IncDecStmt:
			if id, ok := n.X.(*ast.Ident); ok {
				if v := variable(id); v != nil {
					count[v] += 2
				}
			}
		case *ast.CompositeLit:
			// &x as a keyed element (kafka.TopicPartition{Topic: &topic})
			// stores the pointer in a field; it is not read as a write.
			for _, e := range n.Elts {
				if kv, ok := e.(*ast.KeyValueExpr); ok {
					if unary, ok := kv.Value.(*ast.UnaryExpr); ok && unary.Op == token.AND {
						stored[unary] = true
					}
				}
			}
		case *ast.UnaryExpr:
			if id, ok := ast.Unparen(n.X).(*ast.Ident); ok && n.Op == token.AND && !stored[n] {
				if v := variable(id); v != nil {
					escaped[v] = true
				}
			}
		}
		return true
	})
	for v := range literals {
		if count[v] != 1 || escaped[v] {
			delete(literals, v)
		}
	}
	for v := range calls {
		if count[v] != 1 || escaped[v] {
			delete(calls, v)
		}
	}
	return literals, calls
}

// stringsValue is the texts of each element of a []string literal, or of
// the one such literal assigned to a local variable assigned once; nil for
// an element without one.
func stringsValue(arg ast.Expr, info *types.Info, f *flow, literals map[*types.Var]*ast.CompositeLit) ([][]string, bool) {
	arg = ast.Unparen(arg)
	if call, ok := arg.(*ast.CallExpr); ok {
		// A function or a concrete type's method with no parameters whose
		// one statement returns a []string literal (a column list kept in
		// a helper, s.columns()): what that literal holds, its elements
		// read with no variable of the caller known there.
		fn := returnedFunc(call, info)
		if fn == nil || f == nil {
			return nil, false
		}
		r := returned[fn]
		return stringsValue(r.expr, r.info, nil, nil)
	}
	if id, ok := arg.(*ast.Ident); ok {
		v, ok := info.Uses[id].(*types.Var)
		if !ok || literals[v] == nil {
			return nil, false
		}
		arg = literals[v]
	}
	literal, ok := arg.(*ast.CompositeLit)
	if !ok {
		return nil, false
	}
	t := info.TypeOf(literal)
	if t == nil {
		return nil, false
	}
	slice, ok := t.Underlying().(*types.Slice)
	if !ok {
		return nil, false
	}
	if b, ok := slice.Elem().Underlying().(*types.Basic); !ok || b.Info()&types.IsString == 0 {
		return nil, false
	}
	values := [][]string{}
	for _, e := range literal.Elts {
		if f == nil {
			if val := valueOf(e, info, func(*ast.Ident) (value, bool) { return unknown, false }, 1); val.known {
				values = append(values, val.texts)
			} else {
				values = append(values, nil)
			}
		} else if val := stringValue(e, info, f); val.known {
			values = append(values, val.texts)
		} else {
			values = append(values, nil)
		}
	}
	return values, true
}

// structs prints the fields of the struct types a file declares at package
// level: the exported ones and the embedded ones (encoding/json writes no
// other, nor one tagged json:"-").
func structs(file *ast.File, info *types.Info, emit func(fact), where func(token.Pos) (string, int, int)) {
	var holds func(t types.Type, field *structField, seen map[types.Type]bool, depth int)
	holds = func(t types.Type, field *structField, seen map[types.Type]bool, depth int) {
		if t == nil || depth > 8 || seen[t] {
			return
		}
		seen[t] = true
		switch u := types.Unalias(t).(type) {
		case *types.Pointer:
			holds(u.Elem(), field, seen, depth+1)
		case *types.Slice:
			holds(u.Elem(), field, seen, depth+1)
		case *types.Array:
			holds(u.Elem(), field, seen, depth+1)
		case *types.Map:
			holds(u.Key(), field, seen, depth+1)
			holds(u.Elem(), field, seen, depth+1)
		case *types.Chan:
			holds(u.Elem(), field, seen, depth+1)
		case *types.Interface:
			field.Interface = true
		case *types.Struct:
			for i := 0; i < u.NumFields(); i++ {
				holds(u.Field(i).Type(), field, seen, depth+1)
			}
		case *types.Named:
			args := u.TypeArgs()
			for i := 0; args != nil && i < args.Len(); i++ {
				holds(args.At(i), field, seen, depth+1)
			}
			obj := u.Obj()
			if obj.Pkg() == nil {
				return // error, any's underlying: not a declaration
			}
			f, line, _ := where(obj.Pos())
			if f == "" || strings.HasPrefix(f, "vendor/") || strings.Contains(f, "/vendor/") {
				return // a library's type
			}
			if types.IsInterface(u) {
				field.Interface = true
				return
			}
			field.Types = append(field.Types, namedType{Package: obj.Pkg().Path(), Name: obj.Name(), File: f, Line: line})
			// A named slice, map, array, pointer or channel (type Labels
			// []Label) holds what its underlying type holds; a struct's
			// fields are printed with the struct itself.
			if _, ok := u.Underlying().(*types.Struct); !ok {
				holds(u.Underlying(), field, seen, depth+1)
			}
		}
	}
	for _, decl := range file.Decls {
		gen, ok := decl.(*ast.GenDecl)
		if !ok || gen.Tok != token.TYPE {
			continue
		}
		for _, spec := range gen.Specs {
			ts, ok := spec.(*ast.TypeSpec)
			if !ok {
				continue
			}
			obj, ok := info.Defs[ts.Name].(*types.TypeName)
			if !ok || obj.IsAlias() {
				continue
			}
			st, ok := obj.Type().Underlying().(*types.Struct)
			if !ok {
				continue
			}
			out := fact{Kind: "struct", Type: &namedType{Package: obj.Pkg().Path(), Name: obj.Name()}}
			out.File, out.Line, _ = where(ts.Name.Pos())
			for i := 0; i < st.NumFields(); i++ {
				v := st.Field(i)
				if !v.Exported() && !v.Embedded() {
					continue
				}
				// json:"-" omits the field; json:"-," names it "-".
				if reflect.StructTag(st.Tag(i)).Get("json") == "-" {
					continue
				}
				_, line, _ := where(v.Pos())
				field := structField{Name: v.Name(), Line: line, Embedded: v.Embedded()}
				holds(v.Type(), &field, map[types.Type]bool{}, 0)
				if len(field.Types) > 0 || field.Interface {
					out.Fields = append(out.Fields, field)
				}
			}
			if len(out.Fields) > 0 {
				emit(out)
			}
		}
	}
}

const protoimplPath = "google.golang.org/protobuf/runtime/protoimpl"

// protoimplType reports whether a composite literal's type is written as
// protoimpl.<name> of protobuf-go's runtime package.
func protoimplType(lit *ast.CompositeLit, info *types.Info, name string) bool {
	sel, ok := lit.Type.(*ast.SelectorExpr)
	if !ok {
		return false
	}
	obj, ok := info.Uses[sel.Sel].(*types.TypeName)
	return ok && obj.Name() == name && obj.Pkg() != nil && obj.Pkg().Path() == protoimplPath
}

// protoFiles emits a "protofile" fact for each protoimpl.TypeBuilder that
// protoc-gen-go writes in a generated file's init: the raw descriptor its
// DescBuilder holds, NumEnums and NumMessages, and the Go types its GoTypes
// lists, which protobuf-go orders as the file's enums then its messages in
// its flattened ordering.
func protoFiles(file *ast.File, info *types.Info, emit func(fact), where func(token.Pos) (string, int, int), named func(types.Type) *namedType) {
	// Package-level variables of the file and their initial values.
	values := map[types.Object]ast.Expr{}
	for _, decl := range file.Decls {
		gen, ok := decl.(*ast.GenDecl)
		if !ok || (gen.Tok != token.VAR && gen.Tok != token.CONST) {
			continue
		}
		for _, spec := range gen.Specs {
			vs, ok := spec.(*ast.ValueSpec)
			if !ok || len(vs.Values) != len(vs.Names) {
				continue
			}
			for i, name := range vs.Names {
				if obj := info.Defs[name]; obj != nil {
					values[obj] = vs.Values[i]
				}
			}
		}
	}
	initial := func(e ast.Expr) ast.Expr {
		if id, ok := ast.Unparen(e).(*ast.Ident); ok {
			if v, ok := values[info.Uses[id]]; ok {
				return v
			}
		}
		return e
	}
	// The bytes of a RawDescriptor: a string constant, a []byte literal of
	// constants, or either passed through a conversion or
	// unsafe.Slice(unsafe.StringData(s), len(s)).
	var raw func(e ast.Expr, depth int) ([]byte, bool)
	raw = func(e ast.Expr, depth int) ([]byte, bool) {
		if depth > 4 {
			return nil, false
		}
		e = ast.Unparen(e)
		if tv, ok := info.Types[e]; ok && tv.Value != nil && tv.Value.Kind() == constant.String {
			return []byte(constant.StringVal(tv.Value)), true
		}
		switch x := initial(e).(type) {
		case *ast.CompositeLit:
			out := make([]byte, 0, len(x.Elts))
			for _, elt := range x.Elts {
				tv, ok := info.Types[elt]
				if !ok || tv.Value == nil {
					return nil, false
				}
				b, exact := constant.Uint64Val(constant.ToInt(tv.Value))
				if !exact || b > 255 {
					return nil, false
				}
				out = append(out, byte(b))
			}
			return out, true
		case *ast.CallExpr:
			for _, arg := range x.Args {
				if b, ok := raw(arg, depth+1); ok {
					return b, true
				}
			}
		case *ast.Ident:
			if x != e {
				return raw(x, depth+1)
			}
		}
		return nil, false
	}
	count := func(e ast.Expr) int {
		if tv, ok := info.Types[e]; ok && tv.Value != nil {
			if n, exact := constant.Int64Val(constant.ToInt(tv.Value)); exact {
				return int(n)
			}
		}
		return -1
	}
	ast.Inspect(file, func(n ast.Node) bool {
		lit, ok := n.(*ast.CompositeLit)
		if !ok || !protoimplType(lit, info, "TypeBuilder") {
			return true
		}
		out := fact{Kind: "protofile", Enums: -1, MessageCount: -1}
		out.File, out.Line, _ = where(lit.Pos())
		goTypes := false
		for _, elt := range lit.Elts {
			kv, ok := elt.(*ast.KeyValueExpr)
			if !ok {
				continue
			}
			key, _ := kv.Key.(*ast.Ident)
			if key == nil {
				continue
			}
			switch key.Name {
			case "File":
				desc, ok := ast.Unparen(kv.Value).(*ast.CompositeLit)
				if !ok || !protoimplType(desc, info, "DescBuilder") {
					continue
				}
				for _, d := range desc.Elts {
					field, ok := d.(*ast.KeyValueExpr)
					if !ok {
						continue
					}
					name, _ := field.Key.(*ast.Ident)
					if name == nil {
						continue
					}
					switch name.Name {
					case "RawDescriptor":
						out.Raw, _ = raw(field.Value, 0)
					case "NumEnums":
						out.Enums = count(field.Value)
					case "NumMessages":
						out.MessageCount = count(field.Value)
					}
				}
			case "GoTypes":
				list, ok := initial(kv.Value).(*ast.CompositeLit)
				if !ok {
					continue
				}
				goTypes = true
				for _, item := range list.Elts {
					tv := info.Types[item]
					if tv.IsNil() || tv.Type == nil {
						out.Types = append(out.Types, nil)
						continue
					}
					out.Types = append(out.Types, named(tv.Type))
				}
			}
		}
		if out.Raw != nil && goTypes && out.Enums >= 0 && out.MessageCount >= 0 {
			emit(out)
		}
		return true
	})
}

// unknownText stands for text the evaluator cannot give.
const unknownText = Placeholder

// literalKey is the key under which an evaluated Kubernetes object keeps
// where its literal is written, until it is emitted.
const literalKey = "\x00literal"

// encodedKey marks the value encoding/json writes for a value (a config
// file a ConfigMap carries): {encodedKey: value} until string(...) turns
// it into the JSON text.
const encodedKey = "\x00json"

// objectSource is a function declaration and the type information of the
// package that declares it.
type objectSource struct {
	decl *ast.FuncDecl
	info *types.Info
}

// assignment is what one statement gives a variable: a value, or elements
// appended to it (x = append(x, a, b) or append(x, s...)).
type assignment struct {
	value    ast.Expr
	appended []ast.Expr
	spread   ast.Expr
	info     *types.Info
}

// frame is one call being evaluated: its function's parameters, bound to
// the values of the call's arguments, and a key naming those values.
type frame struct {
	params map[*types.Var]any
	key    string
}

type cacheKey struct {
	object any
	frame  string
}

// objectEval evaluates expressions of a Kubernetes object literal to the
// JSON the object serializes to, as far as the source gives it: constants,
// literals (fields named by their json tags), local variables (every value
// assigned and every element appended, wherever it happens in the
// function), append, fmt.Sprintf, and calls of the module's own functions
// (their return values, with their parameters bound to the arguments'
// values). Anything else is unknown: a string becomes unknownText, any
// other value is left out.
type objectEval struct {
	functions map[*types.Func]objectSource
	assigned  map[*types.Var][]assignment
	active    map[cacheKey]bool
	values    map[cacheKey]any
	frames    []frame
	position  func(token.Pos) string
}

func newObjectEval(position func(token.Pos) string) *objectEval {
	return &objectEval{
		functions: map[*types.Func]objectSource{},
		assigned:  map[*types.Var][]assignment{},
		active:    map[cacheKey]bool{},
		values:    map[cacheKey]any{},
		position:  position,
	}
}

// add indexes one checked package's functions and assignments.
func (ev *objectEval) add(files []*ast.File, info *types.Info) {
	record := func(id *ast.Ident, value ast.Expr) {
		v, ok := info.Defs[id].(*types.Var)
		if !ok || v == nil {
			v, ok = info.Uses[id].(*types.Var)
		}
		if !ok || v == nil {
			return
		}
		if call, ok := ast.Unparen(value).(*ast.CallExpr); ok && len(call.Args) > 0 {
			if b, ok := info.Uses[identOf(call.Fun)].(*types.Builtin); ok && b.Name() == "append" {
				if first, ok := ast.Unparen(call.Args[0]).(*ast.Ident); ok && info.Uses[first] == v {
					a := assignment{info: info}
					if call.Ellipsis.IsValid() {
						a.appended, a.spread = call.Args[1:len(call.Args)-1], call.Args[len(call.Args)-1]
					} else {
						a.appended = call.Args[1:]
					}
					ev.assigned[v] = append(ev.assigned[v], a)
					return
				}
			}
		}
		ev.assigned[v] = append(ev.assigned[v], assignment{value: value, info: info})
	}
	for _, file := range files {
		ast.Inspect(file, func(node ast.Node) bool {
			switch n := node.(type) {
			case *ast.FuncDecl:
				if fn, ok := info.Defs[n.Name].(*types.Func); ok && n.Body != nil {
					ev.functions[fn] = objectSource{n, info}
				}
			case *ast.AssignStmt:
				if len(n.Lhs) == len(n.Rhs) && (n.Tok == token.ASSIGN || n.Tok == token.DEFINE) {
					for i, lhs := range n.Lhs {
						if id, ok := lhs.(*ast.Ident); ok {
							record(id, n.Rhs[i])
						}
					}
				} else if len(n.Rhs) == 1 && (n.Tok == token.ASSIGN || n.Tok == token.DEFINE) {
					// b, err := f(...): b is f's first result.
					if _, ok := ast.Unparen(n.Rhs[0]).(*ast.CallExpr); ok {
						if id, ok := n.Lhs[0].(*ast.Ident); ok {
							record(id, n.Rhs[0])
						}
					}
				}
			case *ast.ValueSpec:
				if len(n.Names) == len(n.Values) {
					for i, id := range n.Names {
						record(id, n.Values[i])
					}
				}
			}
			return true
		})
	}
}

func identOf(e ast.Expr) *ast.Ident {
	switch x := ast.Unparen(e).(type) {
	case *ast.Ident:
		return x
	case *ast.SelectorExpr:
		return x.Sel
	case *ast.IndexExpr:
		return identOf(x.X)
	case *ast.IndexListExpr:
		return identOf(x.X)
	}
	return nil
}

func constantJSON(v constant.Value) any {
	switch v.Kind() {
	case constant.String:
		return constant.StringVal(v)
	case constant.Bool:
		return constant.BoolVal(v)
	case constant.Int:
		if i, ok := constant.Int64Val(v); ok {
			return i
		}
	case constant.Float:
		f, _ := constant.Float64Val(v)
		return f
	}
	return nil
}

func isString(t types.Type) bool {
	b, ok := t.Underlying().(*types.Basic)
	return ok && b.Info()&types.IsString != 0
}

// The registration functions protoc-gen-go-grpc and protoc-gen-connect-go
// generate: RegisterXServer(s, srv XServer) and, in a package ending in
// "connect", NewXHandler(svc XHandler, opts...).
var (
	grpcRegister   = regexp.MustCompile(`^Register(\w+)Server$`)
	connectHandler = regexp.MustCompile(`^New(\w+)Handler$`)
)

// serverRegistration is a "grpc_server" fact of a call registering a gRPC or
// Connect service: Method the service's simple name, Declared "grpc" or
// "connect", Type the static type of the value serving it (absent when it
// is an interface, whose dynamic type is not known) and Methods the
// methods of its method set declared in the module.
func serverRegistration(fn *types.Func, call *ast.CallExpr, info *types.Info, named func(types.Type) *namedType, where func(token.Pos) (string, int, int)) (fact, bool) {
	sig, ok := fn.Type().(*types.Signature)
	if !ok || sig.Recv() != nil || fn.Pkg() == nil {
		return fact{}, false
	}
	var service, protocol string
	index := 0
	if m := grpcRegister.FindStringSubmatch(fn.Name()); m != nil && sig.Params().Len() == 2 {
		service, protocol, index = m[1], "grpc", 1
	} else if m := connectHandler.FindStringSubmatch(fn.Name()); m != nil && strings.HasSuffix(fn.Pkg().Name(), "connect") && sig.Params().Len() >= 1 {
		service, protocol = m[1], "connect"
	} else {
		return fact{}, false
	}
	param := sig.Params().At(index).Type()
	if n, ok := types.Unalias(param).(*types.Named); !ok || !types.IsInterface(param) ||
		(n.Obj().Name() != service+"Server" && n.Obj().Name() != service+"Handler") {
		return fact{}, false
	}
	if index >= len(call.Args) {
		return fact{}, false
	}
	out := fact{Kind: "grpc_server", Method: service, Declared: protocol}
	out.File, out.Line, out.Column = where(call.Pos())
	t := info.TypeOf(call.Args[index])
	if t == nil {
		return out, true
	}
	if types.IsInterface(t) {
		// The value's dynamic type is not known here: the module's types
		// that implement its static interface serve it, once every
		// package is checked (implementedServers).
		pendingServers = append(pendingServers, pendingServer{out, t})
		return fact{}, false
	}
	out.Type = named(t)
	out.Elements = serverMethods(t, where)
	return out, true
}

// generatedMarker is the comment the Go convention puts before the package
// clause of a generated file (https://go.dev/s/generatedcode).
var (
	generatedMarker = regexp.MustCompile(`(?m)^// Code generated .* DO NOT EDIT\.$`)
	packageClause   = regexp.MustCompile(`(?m)^package\s`)
)

// generatedSource says whether the file at path is generated. Files are
// parsed without comments, so the marker is read from the text before the
// package clause.
func generatedSource(path string) bool {
	data, err := os.ReadFile(path)
	if err != nil {
		return false
	}
	if i := packageClause.FindIndex(data); i != nil {
		data = data[:i[0]]
	}
	return generatedMarker.Match(data)
}

// wireName is a gRPC-style method name as it travels on the wire.
var wireName = regexp.MustCompile(`^/([A-Za-z_][\w.]*)/([A-Za-z_]\w*)$`)

// wireStrings are the "/package.Service/Method" constants node's
// expressions hold, as the type checker evaluates them (a literal or a
// named constant).
func wireStrings(node ast.Node, info *types.Info) map[string]bool {
	found := map[string]bool{}
	ast.Inspect(node, func(n ast.Node) bool {
		e, ok := n.(ast.Expr)
		if !ok {
			return true
		}
		if tv, ok := info.Types[e]; ok && tv.Value != nil && tv.Value.Kind() == constant.String {
			if text := constant.StringVal(tv.Value); wireName.MatchString(text) {
				found[text] = true
			}
		}
		return true
	})
	return found
}

func rpcOf(wire string) string {
	return wireName.FindStringSubmatch(wire)[2]
}

// wireContracts reads the module's generated RPC code by what it sends,
// whatever generator wrote it and whatever it names its types:
//
//   - a method of a generated type whose body holds the wire name of an rpc
//     of its own name ("/pkg.Agent/GetManifest" in GetManifest) is a
//     client stub of that rpc; a call, outside generated code, of such a
//     method, or of a method of that name through an interface a stub type
//     implements and no type the module declares outside tests and
//     generated code does (other than by a method serving the rpc: a
//     method of a type implementing a server interface), is a client call
//     ("grpc_wire_call").
//   - an interface whose method generated code calls in a function that
//     holds the wire name of an rpc of the method's name (the dispatch
//     srv.(AgentServer).GetManifest(...) beside "/pkg.Agent/GetManifest")
//     is that rpc's server interface; a call, outside generated code, of a
//     generated function passing a value to a parameter of that interface
//     registers the value as the service's server ("grpc_server", Declared
//     "generated"). Calls through a server interface are not client calls.
func wireContracts(checked map[string]*checkedPackage, units []*checkedPackage, generated map[string]bool, emit func(fact), where func(token.Pos) (string, int, int), named func(types.Type) *namedType) {
	type stub struct {
		t     *types.Named
		wires map[string][]string // method -> wire names
	}
	stubs := map[*types.Named]*stub{}
	served := map[*types.Named]map[string][]string{} // interface -> method -> wires
	keys := make([]string, 0, len(checked))
	for k := range checked {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	for _, k := range keys {
		c := checked[k]
		if c == nil || c.pkg == nil {
			continue
		}
		for _, file := range c.files {
			if f, _, _ := where(file.Pos()); !generated[f] {
				continue
			}
			for _, decl := range file.Decls {
				fd, ok := decl.(*ast.FuncDecl)
				if !ok || fd.Body == nil {
					continue
				}
				wires := wireStrings(fd.Body, c.info)
				if len(wires) == 0 {
					continue
				}
				byRPC := map[string][]string{}
				for w := range wires {
					byRPC[rpcOf(w)] = append(byRPC[rpcOf(w)], w)
				}
				if fn, ok := c.info.Defs[fd.Name].(*types.Func); ok && fd.Recv != nil {
					if recv := fn.Type().(*types.Signature).Recv(); recv != nil {
						t := recv.Type()
						if p, ok := t.(*types.Pointer); ok {
							t = p.Elem()
						}
						if n, ok := types.Unalias(t).(*types.Named); ok && !types.IsInterface(n) && len(byRPC[fd.Name.Name]) > 0 {
							s := stubs[n]
							if s == nil {
								s = &stub{n, map[string][]string{}}
								stubs[n] = s
							}
							s.wires[fd.Name.Name] = append(s.wires[fd.Name.Name], byRPC[fd.Name.Name]...)
						}
					}
				}
				ast.Inspect(fd.Body, func(n ast.Node) bool {
					sel, ok := n.(*ast.SelectorExpr)
					if !ok {
						return true
					}
					selection := c.info.Selections[sel]
					if selection == nil || (selection.Kind() != types.MethodVal && selection.Kind() != types.MethodExpr) {
						return true
					}
					recv := selection.Recv()
					in, ok := types.Unalias(recv).(*types.Named)
					if !ok || !types.IsInterface(in) || len(byRPC[sel.Sel.Name]) == 0 {
						return true
					}
					if served[in] == nil {
						served[in] = map[string][]string{}
					}
					served[in][sel.Sel.Name] = append(served[in][sel.Sel.Name], byRPC[sel.Sel.Name]...)
					return true
				})
			}
		}
	}
	if len(stubs) == 0 && len(served) == 0 {
		return
	}
	var stubList []*stub
	for _, s := range stubs {
		stubList = append(stubList, s)
	}
	sort.Slice(stubList, func(i, j int) bool {
		return typeKey(stubList[i].t) < typeKey(stubList[j].t)
	})
	// Concrete types the module declares outside tests and generated
	// code: an interface one of them implements may hold a local value
	// (an in-process implementation), so calls through it are not read as
	// sent.
	var local []types.Type
	localSeen := map[string]bool{}
	for _, k := range keys {
		c := checked[k]
		if c == nil || c.pkg == nil {
			continue
		}
		scope := c.pkg.Scope()
		for _, name := range scope.Names() {
			obj, ok := scope.Lookup(name).(*types.TypeName)
			if !ok || obj.IsAlias() {
				continue
			}
			n, ok := obj.Type().(*types.Named)
			if !ok || types.IsInterface(n) || n.TypeParams().Len() > 0 {
				continue
			}
			file, line, column := where(obj.Pos())
			at := fmt.Sprintf("%s:%d:%d", file, line, column)
			if file == "" || strings.HasSuffix(file, "_test.go") || generated[file] || localSeen[at] {
				continue
			}
			localSeen[at] = true
			local = append(local, n)
		}
	}
	// The methods that serve rpcs: those of the method sets of local types
	// implementing a server interface (a promoted method by where it is
	// declared). The server side mirrors the client's signatures, so a
	// local value whose method serves the rpc is the far end of the
	// interface, not an in-process stand-in for it.
	serving := map[token.Pos]bool{}
	for _, t := range local {
		p := types.NewPointer(t)
		for in := range served {
			iface, ok := in.Underlying().(*types.Interface)
			if !ok || !types.Implements(p, iface) {
				continue
			}
			set := types.NewMethodSet(p)
			for i := 0; i < iface.NumMethods(); i++ {
				if sel := set.Lookup(iface.Method(i).Pkg(), iface.Method(i).Name()); sel != nil {
					serving[sel.Obj().Pos()] = true
				}
			}
		}
	}
	type held struct {
		iface  *types.Interface
		method string
	}
	heldLocally := map[held]bool{}
	implementedLocally := func(iface *types.Interface, method string) bool {
		key := held{iface, method}
		if v, ok := heldLocally[key]; ok {
			return v
		}
		v := false
		for _, t := range local {
			p := types.NewPointer(t)
			if !types.Implements(t, iface) && !types.Implements(p, iface) {
				continue
			}
			if sel := types.NewMethodSet(p).Lookup(nil, method); sel == nil || !serving[sel.Obj().Pos()] {
				v = true
				break
			}
		}
		heldLocally[key] = v
		return v
	}
	isServed := func(t types.Type) bool {
		n, ok := types.Unalias(t).(*types.Named)
		return ok && served[n] != nil
	}
	sendsOf := func(recv types.Type, method string) []string {
		t := recv
		if p, ok := t.(*types.Pointer); ok {
			t = p.Elem()
		}
		if n, ok := types.Unalias(t).(*types.Named); ok {
			if s := stubs[n]; s != nil {
				return s.wires[method]
			}
		}
		iface, ok := recv.Underlying().(*types.Interface)
		if !ok || isServed(recv) || implementedLocally(iface, method) {
			return nil
		}
		var found []string
		for _, s := range stubList {
			if len(s.wires[method]) == 0 {
				continue
			}
			if types.Implements(s.t, iface) || types.Implements(types.NewPointer(s.t), iface) {
				found = append(found, s.wires[method]...)
			}
		}
		return found
	}
	for _, c := range units {
		for _, file := range c.files {
			if f, _, _ := where(file.Pos()); generated[f] {
				continue
			}
			ast.Inspect(file, func(n ast.Node) bool {
				call, ok := n.(*ast.CallExpr)
				if !ok {
					return true
				}
				if sel, ok := ast.Unparen(call.Fun).(*ast.SelectorExpr); ok {
					if selection := c.info.Selections[sel]; selection != nil && selection.Kind() == types.MethodVal {
						if wires := sendsOf(selection.Recv(), sel.Sel.Name); len(wires) > 0 {
							sort.Strings(wires)
							out := fact{Kind: "grpc_wire_call", Method: sel.Sel.Name, Wires: slicesCompact(wires)}
							out.File, out.Line, out.Column = where(call.Pos())
							_, out.NameLine, out.NameColumn = where(sel.Sel.Pos())
							emit(out)
						}
					}
				}
				fn := calleeFunc(call, c.info)
				if fn == nil {
					return true
				}
				if f, _, _ := where(fn.Pos()); !generated[f] {
					return true
				}
				sig, ok := fn.Type().(*types.Signature)
				if !ok {
					return true
				}
				for i := 0; i < sig.Params().Len() && i < len(call.Args); i++ {
					n, ok := types.Unalias(sig.Params().At(i).Type()).(*types.Named)
					if !ok || served[n] == nil {
						continue
					}
					services := map[string]bool{}
					for _, wires := range served[n] {
						for _, w := range wires {
							services[wireName.FindStringSubmatch(w)[1]] = true
						}
					}
					names := make([]string, 0, len(services))
					for s := range services {
						names = append(names, s)
					}
					sort.Strings(names)
					for _, service := range names {
						out := fact{Kind: "grpc_server", Method: service, Declared: "generated"}
						out.File, out.Line, out.Column = where(call.Pos())
						t := c.info.TypeOf(call.Args[i])
						if t == nil {
							emit(out)
							continue
						}
						if types.IsInterface(t) {
							pendingServers = append(pendingServers, pendingServer{out, t})
							continue
						}
						out.Type = named(t)
						out.Elements = serverMethods(t, where)
						emit(out)
					}
				}
				return true
			})
		}
	}
}

func slicesCompact(sorted []string) []string {
	var out []string
	for i, s := range sorted {
		if i == 0 || s != sorted[i-1] {
			out = append(out, s)
		}
	}
	return out
}

// serverMethods are the methods of t's method set (or of *t's) that the
// module declares, as elements keyed by name.
func serverMethods(t types.Type, where func(token.Pos) (string, int, int)) []element {
	methods := types.NewMethodSet(t)
	if _, ok := t.Underlying().(*types.Pointer); !ok {
		methods = types.NewMethodSet(types.NewPointer(t))
	}
	var found []element
	for i := 0; i < methods.Len(); i++ {
		m := methods.At(i).Obj()
		file, line, column := where(m.Pos())
		if file == "" {
			continue
		}
		found = append(found, element{Key: m.Name(), argument: argument{Ref: fmt.Sprintf("f:%s:%d:%d", file, line, column)}})
	}
	return found
}

// pendingServer is a registration whose value has an interface type
// (opts.dispatcher, a field of type dispatcher.Dispatcher).
type pendingServer struct {
	out   fact
	iface types.Type
}

var pendingServers []pendingServer

// implementedServers emits the pending registrations: each with the
// methods of every concrete type the module declares, outside tests and
// generated files, whose value or pointer implements the registered
// value's static interface (Via "implements"), as the type checker reads
// them. Generated Unimplemented stubs are left out, as they serve no rpc.
func implementedServers(packages []*types.Package, generated func(string) bool, emit func(fact), where func(token.Pos) (string, int, int)) {
	var candidates []types.Type
	seen := map[string]bool{}
	for _, pkg := range packages {
		scope := pkg.Scope()
		for _, name := range scope.Names() {
			obj, ok := scope.Lookup(name).(*types.TypeName)
			if !ok || obj.IsAlias() || strings.HasPrefix(name, "Unimplemented") {
				continue
			}
			n, ok := obj.Type().(*types.Named)
			if !ok || types.IsInterface(n) || n.TypeParams().Len() > 0 {
				continue
			}
			file, line, column := where(obj.Pos())
			at := fmt.Sprintf("%s:%d:%d", file, line, column)
			if file == "" || strings.HasSuffix(file, "_test.go") || generated(file) || seen[at] {
				continue
			}
			seen[at] = true
			candidates = append(candidates, n)
		}
	}
	for _, p := range pendingServers {
		iface, ok := p.iface.Underlying().(*types.Interface)
		if !ok {
			emit(p.out)
			continue
		}
		out := p.out
		for _, c := range candidates {
			if !types.Implements(c, iface) && !types.Implements(types.NewPointer(c), iface) {
				continue
			}
			out.Via = "implements"
			out.Elements = append(out.Elements, serverMethods(c, where)...)
		}
		emit(out)
	}
	pendingServers = nil
}

// isBytes says whether t is a byte slice, which holds encoded text rather
// than a list of values.
func isBytes(t types.Type) bool {
	s, ok := t.Underlying().(*types.Slice)
	if !ok {
		return false
	}
	b, ok := s.Elem().Underlying().(*types.Basic)
	return ok && b.Kind() == types.Byte
}

func (ev *objectEval) frameKey() string {
	if len(ev.frames) == 0 {
		return ""
	}
	return ev.frames[len(ev.frames)-1].key
}

// eval is e's value; depth counts the variables and calls followed, not
// literal nesting.
func (ev *objectEval) eval(e ast.Expr, info *types.Info, depth int) any {
	e = ast.Unparen(e)
	if depth > 12 || e == nil {
		return nil
	}
	if tv, ok := info.Types[e]; ok && tv.Value != nil {
		return constantJSON(tv.Value)
	}
	switch x := e.(type) {
	case *ast.CompositeLit:
		return ev.literal(x, info, depth)
	case *ast.UnaryExpr:
		if x.Op == token.AND {
			return ev.eval(x.X, info, depth)
		}
	case *ast.Ident:
		if v, ok := info.Uses[x].(*types.Var); ok {
			return ev.variable(v, depth+1)
		}
	case *ast.CallExpr:
		return ev.call(x, info, depth)
	case *ast.FuncLit:
		// A function a helper returns for its caller to run (a render
		// function closing over the helper's parameters): what it returns.
		sig, ok := info.TypeOf(x).(*types.Signature)
		if !ok || sig.Results().Len() == 0 {
			return nil
		}
		_, slice := sig.Results().At(0).Type().Underlying().(*types.Slice)
		return ev.results(x.Body, info, slice, nil, depth+1)
	case *ast.BinaryExpr:
		if x.Op == token.ADD && isString(info.TypeOf(x)) {
			a, ok := ev.eval(x.X, info, depth+1).(string)
			if !ok {
				a = unknownText
			}
			b, ok := ev.eval(x.Y, info, depth+1).(string)
			if !ok {
				b = unknownText
			}
			return a + b
		}
	}
	return nil
}

func (ev *objectEval) literal(x *ast.CompositeLit, info *types.Info, depth int) any {
	t := info.TypeOf(x)
	if t == nil {
		return nil
	}
	switch u := t.Underlying().(type) {
	case *types.Struct:
		out := map[string]any{}
		for i, elt := range x.Elts {
			var field *types.Var
			var tag string
			value := elt
			if kv, ok := elt.(*ast.KeyValueExpr); ok {
				key, _ := kv.Key.(*ast.Ident)
				if key == nil {
					continue
				}
				for j := 0; j < u.NumFields(); j++ {
					if u.Field(j).Name() == key.Name {
						field, tag = u.Field(j), u.Tag(j)
					}
				}
				value = kv.Value
			} else if i < u.NumFields() {
				field, tag = u.Field(i), u.Tag(i)
			}
			if field == nil {
				continue
			}
			name := strings.Split(reflect.StructTag(tag).Get("json"), ",")[0]
			if name == "-" {
				continue
			}
			v := ev.eval(value, info, depth)
			if name == "" && field.Embedded() {
				if inner, ok := v.(map[string]any); ok {
					for k, w := range inner {
						out[k] = w
					}
				}
				continue
			}
			if name == "" {
				name = field.Name()
			}
			if v == nil {
				if !isString(field.Type()) {
					continue
				}
				v = unknownText
			}
			out[name] = v
		}
		if kind, version, ok := kubernetesObject(t); ok {
			if _, ok := out["kind"]; !ok {
				out["kind"] = kind
			}
			if _, ok := out["apiVersion"]; !ok {
				out["apiVersion"] = version
			}
			out[literalKey] = ev.position(x.Pos())
		}
		return out
	case *types.Slice, *types.Array:
		var elem types.Type
		if s, ok := u.(*types.Slice); ok {
			elem = s.Elem()
		} else {
			elem = u.(*types.Array).Elem()
		}
		out := []any{}
		for _, elt := range x.Elts {
			if kv, ok := elt.(*ast.KeyValueExpr); ok {
				elt = kv.Value
			}
			v := ev.eval(elt, info, depth)
			if v == nil && isString(elem) {
				v = unknownText
			}
			if v != nil {
				out = append(out, v)
			}
		}
		return out
	case *types.Map:
		out := map[string]any{}
		for _, elt := range x.Elts {
			kv, ok := elt.(*ast.KeyValueExpr)
			if !ok {
				continue
			}
			key, ok := ev.eval(kv.Key, info, depth).(string)
			if !ok {
				continue
			}
			v := ev.eval(kv.Value, info, depth)
			if v == nil && isString(u.Elem()) {
				v = unknownText
			}
			if v != nil {
				out[key] = v
			}
		}
		return out
	}
	return nil
}

func asList(v any) []any {
	list, _ := v.([]any)
	return list
}

// variable is a variable's value: a parameter's is its argument's; a
// slice's is every element any statement gives it; another variable's is
// its one assigned value.
func (ev *objectEval) variable(v *types.Var, depth int) any {
	for i := len(ev.frames) - 1; i >= 0; i-- {
		if value, ok := ev.frames[i].params[v]; ok {
			return value
		}
	}
	key := cacheKey{v, ev.frameKey()}
	if found, ok := ev.values[key]; ok {
		return found
	}
	if ev.active[key] {
		return nil
	}
	ev.active[key] = true
	value := ev.variableValue(v, depth)
	delete(ev.active, key)
	ev.values[key] = value
	return value
}

func (ev *objectEval) variableValue(v *types.Var, depth int) any {
	found := ev.assigned[v]
	if len(found) == 0 {
		return nil
	}
	if _, ok := v.Type().Underlying().(*types.Slice); ok && !isBytes(v.Type()) {
		out := []any{}
		for _, a := range found {
			if a.value != nil {
				out = append(out, asList(ev.eval(a.value, a.info, depth))...)
				continue
			}
			for _, e := range a.appended {
				if w := ev.eval(e, a.info, depth); w != nil {
					out = append(out, w)
				}
			}
			if a.spread != nil {
				out = append(out, asList(ev.eval(a.spread, a.info, depth))...)
			}
		}
		return out
	}
	if len(found) != 1 || found[0].value == nil {
		return nil
	}
	return ev.eval(found[0].value, found[0].info, depth)
}

func (ev *objectEval) call(x *ast.CallExpr, info *types.Info, depth int) any {
	if tv, ok := info.Types[x.Fun]; ok && tv.IsType() && len(x.Args) == 1 {
		// A conversion: string(b) of encoded JSON is its text.
		v := ev.eval(x.Args[0], info, depth+1)
		if isString(tv.Type) {
			if m, ok := v.(map[string]any); ok {
				if inner, ok := m[encodedKey]; ok {
					return encodedText(inner)
				}
			}
		}
		return v
	}
	switch fn := info.Uses[identOf(x.Fun)].(type) {
	case *types.Builtin:
		if fn.Name() != "append" || len(x.Args) == 0 {
			return nil
		}
		out := append([]any{}, asList(ev.eval(x.Args[0], info, depth+1))...)
		rest := x.Args[1:]
		if x.Ellipsis.IsValid() {
			rest = rest[:len(rest)-1]
		}
		for _, e := range rest {
			if w := ev.eval(e, info, depth+1); w != nil {
				out = append(out, w)
			}
		}
		if x.Ellipsis.IsValid() {
			out = append(out, asList(ev.eval(x.Args[len(x.Args)-1], info, depth+1))...)
		}
		return out
	case *types.Func:
		if fn.Pkg() != nil && fn.Pkg().Path() == "fmt" && fn.Name() == "Sprintf" && len(x.Args) > 0 {
			format, ok := ev.eval(x.Args[0], info, depth+1).(string)
			if !ok {
				return nil
			}
			args := []any{}
			for _, a := range x.Args[1:] {
				w := ev.eval(a, info, depth+1)
				if w == nil {
					w = unknownText
				}
				args = append(args, w)
			}
			return fmt.Sprintf(format, args...)
		}
		if fn.Pkg() != nil && fn.Pkg().Path() == "net" && fn.Name() == "JoinHostPort" && len(x.Args) == 2 {
			host, ok := ev.eval(x.Args[0], info, depth+1).(string)
			if !ok {
				host = unknownText
			}
			port, ok := ev.eval(x.Args[1], info, depth+1).(string)
			if !ok {
				port = unknownText
			}
			if strings.Contains(host, ":") {
				host = "[" + host + "]"
			}
			return host + ":" + port
		}
		if fn.Pkg() != nil && fn.Pkg().Path() == "strconv" && fn.Name() == "Itoa" && len(x.Args) == 1 {
			switch n := ev.eval(x.Args[0], info, depth+1).(type) {
			case int64:
				return strconv.FormatInt(n, 10)
			case float64:
				if n == float64(int64(n)) {
					return strconv.FormatInt(int64(n), 10)
				}
			}
			return unknownText
		}
		if fn.Pkg() != nil && fn.Pkg().Path() == "encoding/json" && (fn.Name() == "Marshal" || fn.Name() == "MarshalIndent") && len(x.Args) > 0 {
			v := ev.eval(x.Args[0], info, depth+1)
			if v == nil {
				return nil
			}
			return map[string]any{encodedKey: v}
		}
		sig, _ := fn.Type().(*types.Signature)
		if sig == nil {
			return nil
		}
		result := ev.returned(fn, ev.arguments(x, sig, info, depth+1), depth+1)
		if sig.Results().Len() == 0 {
			return result
		}
		slice, ok := sig.Results().At(0).Type().Underlying().(*types.Slice)
		if !ok || isBytes(slice) || len(asList(result)) > 0 {
			return result
		}
		// A function the evaluator cannot follow that takes slices of the
		// type it returns (a merge or a filter): the elements it is given.
		out := []any{}
		for _, a := range x.Args {
			t := info.TypeOf(a)
			if t == nil {
				continue
			}
			if s, ok := t.Underlying().(*types.Slice); ok && types.Identical(s.Elem(), slice.Elem()) {
				out = append(out, asList(ev.eval(a, info, depth+1))...)
			}
		}
		if len(out) == 0 {
			return result
		}
		return out
	}
	return nil
}

// arguments are the values a call gives its callee's parameters (a
// variadic parameter's are a list).
func (ev *objectEval) arguments(x *ast.CallExpr, sig *types.Signature, info *types.Info, depth int) []any {
	params := sig.Params()
	values := make([]any, params.Len())
	for i := 0; i < params.Len(); i++ {
		if sig.Variadic() && i == params.Len()-1 {
			if x.Ellipsis.IsValid() && i < len(x.Args) {
				values[i] = ev.eval(x.Args[i], info, depth)
				break
			}
			list := []any{}
			for _, a := range x.Args[min(i, len(x.Args)):] {
				if w := ev.eval(a, info, depth); w != nil {
					list = append(list, w)
				}
			}
			values[i] = list
			break
		}
		if i < len(x.Args) {
			values[i] = ev.eval(x.Args[i], info, depth)
		}
	}
	return values
}

// returned is what a module function returns as its first result, with
// its parameters bound to arguments: every element its return statements
// give for a slice, else the first value one gives.
func (ev *objectEval) returned(fn *types.Func, arguments []any, depth int) any {
	source, ok := ev.functions[fn.Origin()]
	if !ok {
		return nil
	}
	data, _ := json.Marshal(arguments)
	key := cacheKey{fn.Origin(), string(data)}
	if found, ok := ev.values[key]; ok {
		return found
	}
	if ev.active[key] {
		return nil
	}
	ev.active[key] = true
	params := map[*types.Var]any{}
	i := 0
	if fields := source.decl.Type.Params; fields != nil {
		for _, field := range fields.List {
			for _, name := range field.Names {
				if v, ok := source.info.Defs[name].(*types.Var); ok && i < len(arguments) && arguments[i] != nil {
					params[v] = arguments[i]
				}
				i++
			}
			if len(field.Names) == 0 {
				i++
			}
		}
	}
	ev.frames = append(ev.frames, frame{params, fmt.Sprintf("%p:%s", fn.Origin(), data)})
	value := ev.returnedValue(fn, source, depth)
	ev.frames = ev.frames[:len(ev.frames)-1]
	delete(ev.active, key)
	ev.values[key] = value
	return value
}

func (ev *objectEval) returnedValue(fn *types.Func, source objectSource, depth int) any {
	slice := false
	var named *types.Var
	if sig, ok := fn.Type().(*types.Signature); ok && sig.Results().Len() > 0 {
		_, slice = sig.Results().At(0).Type().Underlying().(*types.Slice)
		slice = slice && !isBytes(sig.Results().At(0).Type())
		results := source.decl.Type.Results
		if results != nil && len(results.List[0].Names) > 0 {
			named, _ = source.info.Defs[results.List[0].Names[0]].(*types.Var)
		}
	}
	return ev.results(source.decl.Body, source.info, slice, named, depth)
}

// results is what the return statements of body give as their first
// result: every element for a slice, else the first value one gives.
func (ev *objectEval) results(body *ast.BlockStmt, info *types.Info, slice bool, named *types.Var, depth int) any {
	var list []any
	var first any
	ast.Inspect(body, func(node ast.Node) bool {
		if _, ok := node.(*ast.FuncLit); ok {
			return false
		}
		r, ok := node.(*ast.ReturnStmt)
		if !ok {
			return true
		}
		var v any
		if len(r.Results) > 0 {
			v = ev.eval(r.Results[0], info, depth)
		} else if named != nil {
			// A bare return: the named result's value.
			v = ev.variable(named, depth)
		}
		if slice {
			list = append(list, asList(v)...)
		} else if first == nil {
			first = v
		}
		return true
	})
	if slice {
		return list
	}
	return first
}

// kubernetesObject is the kind and apiVersion of a Kubernetes API object
// type: a type that embeds apimachinery's TypeMeta, declared in an API
// package that registers its group. Every such package (k8s.io/api's and a
// custom resource's alike) declares a GroupName constant, which go/types
// reads from the package itself; the version is the package's name (v1,
// v1beta1). The core group's name is empty, its apiVersion the version
// alone.
func kubernetesObject(t types.Type) (string, string, bool) {
	if p, ok := types.Unalias(t).(*types.Pointer); ok {
		t = p.Elem()
	}
	n, ok := types.Unalias(t).(*types.Named)
	if !ok || n.Obj().Pkg() == nil {
		return "", "", false
	}
	pkg := n.Obj().Pkg()
	s, ok := n.Underlying().(*types.Struct)
	if !ok {
		return "", "", false
	}
	for i := 0; i < s.NumFields(); i++ {
		field := s.Field(i)
		if !field.Embedded() || !isTypeMeta(field.Type()) {
			continue
		}
		group, ok := apiGroup(pkg)
		if !ok {
			return "", "", false
		}
		version := pkg.Name()
		if group != "" {
			version = group + "/" + version
		}
		return n.Obj().Name(), version, true
	}
	return "", "", false
}

// isTypeMeta reports whether t is apimachinery's metav1.TypeMeta.
func isTypeMeta(t types.Type) bool {
	n, ok := types.Unalias(t).(*types.Named)
	return ok && n.Obj().Name() == "TypeMeta" && n.Obj().Pkg() != nil &&
		n.Obj().Pkg().Path() == "k8s.io/apimachinery/pkg/apis/meta/v1"
}

// apiGroup is the string value of an API package's GroupName constant.
func apiGroup(pkg *types.Package) (string, bool) {
	c, ok := pkg.Scope().Lookup("GroupName").(*types.Const)
	if !ok || c.Val().Kind() != constant.String {
		return "", false
	}
	return constant.StringVal(c.Val()), true
}

func objectName(object map[string]any) string {
	metadata, _ := object["metadata"].(map[string]any)
	name, _ := metadata["name"].(string)
	return name
}

// strip removes the literal positions an evaluated value keeps, returning
// the outermost objects' positions in order.
func strip(value any) {
	switch v := value.(type) {
	case map[string]any:
		delete(v, literalKey)
		for _, w := range v {
			strip(w)
		}
	case []any:
		for _, w := range v {
			strip(w)
		}
	}
}

// encodedText is the JSON text of an evaluated value, without the literal
// positions it keeps.
func encodedText(value any) string {
	value = copyValue(value)
	strip(value)
	data, err := json.Marshal(value)
	if err != nil {
		return unknownText
	}
	return string(data)
}

// collectObjects appends the outermost Kubernetes objects in value.
func collectObjects(value any, out *[]map[string]any) {
	switch v := value.(type) {
	case map[string]any:
		if _, ok := v[literalKey]; ok {
			*out = append(*out, v)
			return
		}
		for _, w := range v {
			collectObjects(w, out)
		}
	case []any:
		for _, w := range v {
			collectObjects(w, out)
		}
	}
}

func copyValue(value any) any {
	switch v := value.(type) {
	case map[string]any:
		out := make(map[string]any, len(v))
		for k, w := range v {
			out[k] = copyValue(w)
		}
		return out
	case []any:
		out := make([]any, len(v))
		for i, w := range v {
			out[i] = copyValue(w)
		}
		return out
	}
	return value
}

// objectEmitter emits "k8s_object" facts: each outermost literal of a
// Kubernetes API object type, as the object serializes, as far as the
// source gives it. An object whose name the literal leaves to its
// function's parameters (a helper that makes a component's Service) is
// emitted where the helper is called with arguments that name it instead:
// at each call of a function whose result holds such an object.
type objectEmitter struct {
	ev    *objectEval
	emit  func(fact)
	where func(token.Pos) (string, int, int)
	// Positions of literals whose name is open, and the functions that
	// declare one or call such a function.
	// Functions are named by where they are declared: a package checked
	// with its tests and as an import has two objects for each.
	open      map[string]bool
	producers map[string]bool
	sent      map[string]bool
}

func (o *objectEmitter) send(object map[string]any, pos token.Pos, from string) {
	object = copyValue(object).(map[string]any)
	strip(object)
	out := fact{Kind: "k8s_object", Object: object, Callee: from}
	out.File, out.Line, out.Column = o.where(pos)
	o.emit(out)
}

// literals emits the objects written in file and notes the open ones.
func (o *objectEmitter) literals(file *ast.File, info *types.Info) {
	var function *types.Func
	ast.Inspect(file, func(node ast.Node) bool {
		if decl, ok := node.(*ast.FuncDecl); ok {
			function, _ = info.Defs[decl.Name].(*types.Func)
			return true
		}
		n, ok := node.(*ast.CompositeLit)
		if !ok {
			return true
		}
		if _, _, ok := kubernetesObject(info.TypeOf(n)); !ok {
			return true
		}
		object, ok := o.ev.eval(n, info, 0).(map[string]any)
		if !ok {
			return false
		}
		if strings.Contains(objectName(object), unknownText) {
			o.open[o.ev.position(n.Pos())] = true
			if function != nil {
				o.producers[o.ev.position(function.Pos())] = true
			}
		}
		o.send(object, n.Pos(), "")
		// A literal inside this one (a Pod template's) is part of it.
		return false
	})
}

// spread marks the functions that call a producer, until none is added.
func (o *objectEmitter) spread() {
	calls := map[string][]string{}
	for fn, source := range o.ev.functions {
		at := o.ev.position(fn.Pos())
		ast.Inspect(source.decl.Body, func(node ast.Node) bool {
			if call, ok := node.(*ast.CallExpr); ok {
				if callee, ok := source.info.Uses[identOf(call.Fun)].(*types.Func); ok {
					calls[at] = append(calls[at], o.ev.position(callee.Origin().Pos()))
				}
			}
			return true
		})
	}
	for changed := true; changed; {
		changed = false
		for fn, callees := range calls {
			if o.producers[fn] {
				continue
			}
			for _, callee := range callees {
				if o.producers[callee] {
					o.producers[fn], changed = true, true
					break
				}
			}
		}
	}
}

// calls emits the open objects that calls in file name.
func (o *objectEmitter) calls(file *ast.File, info *types.Info) {
	ast.Inspect(file, func(node ast.Node) bool {
		n, ok := node.(*ast.CallExpr)
		if !ok || len(n.Args) == 0 {
			return true
		}
		fn, ok := info.Uses[identOf(n.Fun)].(*types.Func)
		if !ok || !o.producers[o.ev.position(fn.Origin().Pos())] {
			return true
		}
		var found []map[string]any
		collectObjects(o.ev.call(n, info, 0), &found)
		for _, object := range found {
			from, _ := object[literalKey].(string)
			name := objectName(object)
			if !o.open[from] || name == "" || strings.Contains(name, unknownText) {
				continue
			}
			key := from + "\x00" + name
			if o.sent[key] {
				continue
			}
			o.sent[key] = true
			o.send(object, n.Pos(), from)
		}
		return true
	})
}

// implementations emits, for each named type and each interface with
// methods declared by the packages (and the packages they import, so
// another module of the repository a replace directive points to), that
// the type (or a pointer to it) implements the interface, as the type
// checker decides it: types.Implements, with promoted methods, embedded
// interfaces and identical signatures. Each interface method dispatches to
// the method the type's method set selects for it. Declarations outside
// the repository are dropped by the reader; constraint interfaces are left
// out. A generic type is checked instantiated with its own type parameters.
func implementations(roots []*types.Package, root string, fset *token.FileSet, emit func(fact)) {
	// The toolchain's and the module cache's files are no repository's.
	var outside []string
	for _, dir := range []string{build.Default.GOROOT, os.Getenv("GOMODCACHE")} {
		if dir != "" {
			if abs, err := filepath.Abs(dir); err == nil {
				outside = append(outside, abs+string(filepath.Separator))
			}
		}
	}
	at := func(obj types.Object) (declaredAt, bool) {
		if !obj.Pos().IsValid() {
			return declaredAt{}, false
		}
		p := fset.Position(obj.Pos())
		if p.Filename == "" || !filepath.IsAbs(p.Filename) {
			return declaredAt{}, false
		}
		for _, prefix := range outside {
			if strings.HasPrefix(p.Filename, prefix) {
				return declaredAt{}, false
			}
		}
		rel, err := filepath.Rel(root, p.Filename)
		if err != nil {
			return declaredAt{}, false
		}
		return declaredAt{filepath.ToSlash(rel), p.Line, p.Column, obj.Name()}, true
	}
	var all []*types.Package
	seen := map[*types.Package]bool{}
	var walk func(p *types.Package)
	walk = func(p *types.Package) {
		if p == nil || seen[p] {
			return
		}
		seen[p] = true
		all = append(all, p)
		for _, q := range p.Imports() {
			walk(q)
		}
	}
	for _, p := range roots {
		walk(p)
	}
	type iface struct {
		named *types.Named
		under *types.Interface
		where declaredAt
	}
	byMethod := map[string][]*iface{}
	var concrete, generic, genericInterfaces []*types.Named
	for _, p := range all {
		scope := p.Scope()
		for _, name := range scope.Names() {
			obj, ok := scope.Lookup(name).(*types.TypeName)
			if !ok || obj.IsAlias() {
				continue
			}
			n, ok := obj.Type().(*types.Named)
			if !ok {
				continue
			}
			where, ok := at(obj)
			if !ok {
				continue
			}
			if n.TypeParams().Len() > 0 {
				// A generic type is checked as instantiated with its own
				// type parameters (decorator[C] against Handler[C]).
				if i, ok := n.Underlying().(*types.Interface); ok {
					if i.NumMethods() > 0 && i.IsMethodSet() {
						genericInterfaces = append(genericInterfaces, n)
					}
				} else if _, ok := n.Underlying().(*types.Pointer); !ok {
					generic = append(generic, n)
				}
				continue
			}
			if i, ok := n.Underlying().(*types.Interface); ok {
				if i.NumMethods() == 0 || !i.IsMethodSet() {
					continue
				}
				// Indexed by the name of one method: a type is tried only
				// against interfaces one of its methods may satisfy.
				byMethod[i.Method(0).Name()] = append(byMethod[i.Method(0).Name()], &iface{n, i, where})
				continue
			}
			if _, ok := n.Underlying().(*types.Pointer); ok {
				continue
			}
			concrete = append(concrete, n)
		}
	}
	// Each generic type, instantiated with its own type parameters, and the
	// generic interfaces of as many type parameters instantiated with the
	// same ones: the checker decides whether the one implements the other.
	own := func(n *types.Named) []types.Type {
		var args []types.Type
		for k := 0; k < n.TypeParams().Len(); k++ {
			args = append(args, n.TypeParams().At(k))
		}
		return args
	}
	type candidate struct {
		named      *types.Named
		interfaces map[string][]*iface
	}
	candidates := make([]candidate, 0, len(concrete)+len(generic))
	for _, n := range concrete {
		candidates = append(candidates, candidate{n, byMethod})
	}
	for _, n := range generic {
		args := own(n)
		instance, err := types.Instantiate(nil, n, args, false)
		if err != nil {
			continue
		}
		named, ok := instance.(*types.Named)
		if !ok {
			continue
		}
		interfaces := byMethod
		for _, g := range genericInterfaces {
			if g.TypeParams().Len() != len(args) {
				continue
			}
			instantiated, err := types.Instantiate(nil, g, args, false)
			if err != nil {
				continue
			}
			under, ok := instantiated.Underlying().(*types.Interface)
			if !ok || under.NumMethods() == 0 {
				continue
			}
			where, _ := at(g.Obj())
			copied := map[string][]*iface{}
			for k, v := range interfaces {
				copied[k] = v
			}
			name := under.Method(0).Name()
			copied[name] = append(append([]*iface{}, copied[name]...), &iface{g, under, where})
			interfaces = copied
		}
		candidates = append(candidates, candidate{named, interfaces})
	}
	for _, c := range candidates {
		n := c.named
		where, _ := at(n.Obj())
		pointer := types.NewPointer(n)
		set := types.NewMethodSet(pointer)
		tried := map[*iface]bool{}
		for k := 0; k < set.Len(); k++ {
			for _, i := range c.interfaces[set.At(k).Obj().Name()] {
				if tried[i] {
					continue
				}
				tried[i] = true
				if types.Identical(n, i.named) || n.Origin() == i.named.Origin() {
					continue
				}
				var holder types.Type
				switch {
				case types.Implements(n, i.under):
					holder = n
				case types.Implements(pointer, i.under):
					holder = pointer
				default:
					continue
				}
				implementer, iface := where, i.where
				out := fact{Kind: "implements", Implementer: &implementer, Interface: &iface}
				for m := 0; m < i.under.NumMethods(); m++ {
					method := i.under.Method(m)
					from, ok := at(method.Origin())
					if !ok {
						continue
					}
					obj, _, _ := types.LookupFieldOrMethod(holder, true, method.Pkg(), method.Name())
					fn, ok := obj.(*types.Func)
					if !ok {
						continue
					}
					to, ok := at(fn.Origin())
					if !ok {
						continue
					}
					out.Dispatches = append(out.Dispatches, dispatch{from, to})
				}
				emit(out)
			}
		}
	}
}

// metaPackage is apimachinery's meta/v1, which declares ObjectMeta, the
// Object interface and Condition; its unstructured subpackage declares the
// same accessors.
const metaPackage = "k8s.io/apimachinery/pkg/apis/meta/v1"

// metaHelpers is apimachinery's package of status condition helpers
// (meta.IsStatusConditionTrue, meta.FindStatusCondition, ...).
const metaHelpers = "k8s.io/apimachinery/pkg/api/meta"

func inMetaPackage(obj types.Object) bool {
	if obj == nil || obj.Pkg() == nil {
		return false
	}
	path := obj.Pkg().Path()
	return path == metaPackage || strings.HasPrefix(path, metaPackage+"/")
}

// metadataField is the kind of an ObjectMeta field (its Annotations or
// Labels), "" for any other field.
func metadataField(obj types.Object) string {
	v, ok := obj.(*types.Var)
	if !ok || !v.IsField() || !inMetaPackage(v) {
		return ""
	}
	switch v.Name() {
	case "Annotations":
		return "annotation"
	case "Labels":
		return "label"
	}
	return ""
}

// metadataMethod is the kind of the metadata map an apimachinery accessor
// gets ("get") or sets ("set"): GetAnnotations, SetLabels and the like, of
// ObjectMeta, the Object interface or an Unstructured object.
func metadataMethod(obj types.Object) (string, string) {
	f, ok := obj.(*types.Func)
	if !ok || !inMetaPackage(f) {
		return "", ""
	}
	switch f.Name() {
	case "GetAnnotations":
		return "annotation", "get"
	case "GetLabels":
		return "label", "get"
	case "SetAnnotations":
		return "annotation", "set"
	case "SetLabels":
		return "label", "set"
	}
	return "", ""
}

// calledFunc is the function or method a call names, nil for any other.
func calledFunc(call *ast.CallExpr, info *types.Info) types.Object {
	switch fn := ast.Unparen(call.Fun).(type) {
	case *ast.SelectorExpr:
		return info.Uses[fn.Sel]
	case *ast.Ident:
		return info.Uses[fn]
	}
	return nil
}

// conditionType reports whether t (through a pointer) is a Kubernetes
// status condition: apimachinery's metav1.Condition, or a struct with a
// string Type field and a Status field (the API conventions' required
// condition fields) declared in a package that declares a Kubernetes
// object type (a custom resource's API package).
func conditionType(t types.Type) bool {
	if p, ok := types.Unalias(t).(*types.Pointer); ok {
		t = p.Elem()
	}
	n, ok := types.Unalias(t).(*types.Named)
	if !ok || n.Obj().Pkg() == nil {
		return false
	}
	if n.Obj().Pkg().Path() == metaPackage && n.Obj().Name() == "Condition" {
		return true
	}
	s, ok := n.Underlying().(*types.Struct)
	if !ok {
		return false
	}
	typed, status := false, false
	for i := 0; i < s.NumFields(); i++ {
		f := s.Field(i)
		switch f.Name() {
		case "Type":
			b, ok := f.Type().Underlying().(*types.Basic)
			typed = ok && b.Info()&types.IsString != 0
		case "Status":
			status = true
		}
	}
	return typed && status && declaresObject(n.Obj().Pkg())
}

// declaresObject reports whether a package declares a type that embeds
// apimachinery's TypeMeta.
func declaresObject(pkg *types.Package) bool {
	scope := pkg.Scope()
	for _, name := range scope.Names() {
		tn, ok := scope.Lookup(name).(*types.TypeName)
		if !ok {
			continue
		}
		s, ok := tn.Type().Underlying().(*types.Struct)
		if !ok {
			continue
		}
		for i := 0; i < s.NumFields(); i++ {
			if s.Field(i).Embedded() && isTypeMeta(s.Field(i).Type()) {
				return true
			}
		}
	}
	return false
}

// conditionSlice reports whether t (through a pointer) is a slice of a
// condition type.
func conditionSlice(t types.Type) bool {
	if p, ok := types.Unalias(t).(*types.Pointer); ok {
		t = p.Elem()
	}
	s, ok := t.Underlying().(*types.Slice)
	return ok && conditionType(s.Elem())
}

// constantKey is the string constant an expression evaluates to (or the
// one string a package variable is only ever given), and the name of the
// declared constant or variable it names ("" when it is a literal); ok is
// false when the expression is not a string constant.
func constantKey(expr ast.Expr, info *types.Info, fixed map[*types.Var]string) (string, string, bool) {
	tv, ok := info.Types[expr]
	if !ok || tv.Value == nil || tv.Value.Kind() != constant.String {
		// A package variable only ever given one string (packageValues).
		if id, ok := ast.Unparen(expr).(*ast.Ident); ok {
			if v, ok := info.Uses[id].(*types.Var); ok {
				if value, ok := fixed[v]; ok {
					return value, v.Pkg().Name() + "." + v.Name(), true
				}
			}
		}
		return "", "", false
	}
	name := ""
	e := ast.Unparen(expr)
	// A conversion string(K) or Kind(K) names K.
	if call, ok := e.(*ast.CallExpr); ok && len(call.Args) == 1 {
		if tv, ok := info.Types[call.Fun]; ok && tv.IsType() {
			e = ast.Unparen(call.Args[0])
		}
	}
	var id *ast.Ident
	switch x := e.(type) {
	case *ast.Ident:
		id = x
	case *ast.SelectorExpr:
		id = x.Sel
	}
	if id != nil {
		if c, ok := info.Uses[id].(*types.Const); ok && c.Pkg() != nil {
			name = c.Pkg().Name() + "." + c.Name()
		}
	}
	return constant.StringVal(tv.Value), name, true
}

// metadataUses emits a "k8s_metadata" fact for each Kubernetes annotation
// or label key and status condition type a file writes or reads, as the
// type checker resolves them:
//
//   - a metadata map is an ObjectMeta's Annotations or Labels field (also
//     promoted, as pod.Annotations), the result of an apimachinery
//     GetAnnotations/GetLabels accessor, or a local variable the file
//     stores into one of those fields or passes to SetAnnotations/SetLabels;
//   - writes: m[K] = v on a metadata map, and the keys of a map literal
//     that is the value of an ObjectMeta's Annotations/Labels field, stored
//     into one, passed to a setter or that initializes such a variable;
//     reads: m[K] anywhere else;
//   - a condition type K is written by a literal of a condition type
//     (conditionType) with Type: K, and read by a call of apimachinery's
//     condition helpers, or any call that passes a slice of conditions,
//     with K as an argument, or by comparing a condition's Type with K.
//
// K is a string constant the type checker folds (a literal, a constant of
// any package, string(K)); other keys are not read.
func metadataUses(file *ast.File, info *types.Info, emit func(fact), where func(token.Pos) (string, int, int), fixed map[*types.Var]string) {
	out := func(pos token.Pos, kind string, key ast.Expr, writes bool) {
		value, name, ok := constantKey(key, info, fixed)
		if !ok || value == "" {
			return
		}
		f := fact{Kind: "k8s_metadata", MetaKind: kind, Key: value, Writes: writes, Constant: name}
		f.File, f.Line, f.Column = where(pos)
		emit(f)
	}
	// Local variables that hold a metadata map.
	held := map[*types.Var]string{}
	hold := func(expr ast.Expr, kind string) {
		if id, ok := ast.Unparen(expr).(*ast.Ident); ok {
			if v, ok := info.Uses[id].(*types.Var); ok && !v.IsField() {
				held[v] = kind
			} else if v, ok := info.Defs[id].(*types.Var); ok && !v.IsField() {
				held[v] = kind
			}
		}
	}
	// What kind of metadata map an expression is, "" when it is none.
	var mapKind func(expr ast.Expr) string
	mapKind = func(expr ast.Expr) string {
		switch e := ast.Unparen(expr).(type) {
		case *ast.SelectorExpr:
			if s := info.Selections[e]; s != nil && s.Kind() == types.FieldVal {
				return metadataField(s.Obj())
			}
		case *ast.CallExpr:
			if kind, how := metadataMethod(calledFunc(e, info)); how == "get" {
				return kind
			}
		case *ast.Ident:
			if v, ok := info.Uses[e].(*types.Var); ok {
				return held[v]
			}
		}
		return ""
	}
	// Map literals whose keys are written, by the kind they are.
	literals := map[*ast.CompositeLit]string{}
	literal := func(expr ast.Expr, kind string) {
		if lit, ok := ast.Unparen(expr).(*ast.CompositeLit); ok && kind != "" {
			literals[lit] = kind
		}
	}
	// First pass: the variables stored into metadata and the literals
	// given as metadata.
	ast.Inspect(file, func(node ast.Node) bool {
		switch n := node.(type) {
		case *ast.AssignStmt:
			if len(n.Lhs) != len(n.Rhs) {
				return true
			}
			for i, lhs := range n.Lhs {
				if kind := mapKind(lhs); kind != "" {
					hold(n.Rhs[i], kind)
					literal(n.Rhs[i], kind)
				}
			}
		case *ast.KeyValueExpr:
			id, ok := n.Key.(*ast.Ident)
			if !ok {
				return true
			}
			if kind := metadataField(info.Uses[id]); kind != "" {
				hold(n.Value, kind)
				literal(n.Value, kind)
			}
		case *ast.CallExpr:
			if kind, how := metadataMethod(calledFunc(n, info)); how == "set" && len(n.Args) == 1 {
				hold(n.Args[0], kind)
				literal(n.Args[0], kind)
			}
		}
		return true
	})
	// A variable's initializer is given as metadata too.
	ast.Inspect(file, func(node ast.Node) bool {
		switch n := node.(type) {
		case *ast.AssignStmt:
			if len(n.Lhs) != len(n.Rhs) {
				return true
			}
			for i, lhs := range n.Lhs {
				if id, ok := lhs.(*ast.Ident); ok {
					v, _ := info.Defs[id].(*types.Var)
					if v == nil {
						v, _ = info.Uses[id].(*types.Var)
					}
					if kind := held[v]; v != nil && kind != "" {
						literal(n.Rhs[i], kind)
					}
				}
			}
		case *ast.ValueSpec:
			for i, id := range n.Names {
				if v, ok := info.Defs[id].(*types.Var); ok && held[v] != "" && i < len(n.Values) {
					literal(n.Values[i], held[v])
				}
			}
		}
		return true
	})
	written := map[*ast.IndexExpr]bool{}
	ast.Inspect(file, func(node ast.Node) bool {
		switch n := node.(type) {
		case *ast.AssignStmt:
			for _, lhs := range n.Lhs {
				if ix, ok := ast.Unparen(lhs).(*ast.IndexExpr); ok {
					written[ix] = true
					if kind := mapKind(ix.X); kind != "" {
						out(ix.Pos(), kind, ix.Index, true)
					}
				}
			}
		case *ast.IndexExpr:
			if !written[n] {
				if kind := mapKind(n.X); kind != "" {
					out(n.Pos(), kind, n.Index, false)
				}
			}
		case *ast.CompositeLit:
			if kind := literals[n]; kind != "" {
				for _, element := range n.Elts {
					if kv, ok := element.(*ast.KeyValueExpr); ok {
						out(kv.Pos(), kind, kv.Key, true)
					}
				}
			}
			if tv, ok := info.Types[n]; ok && conditionType(tv.Type) {
				for _, element := range n.Elts {
					kv, ok := element.(*ast.KeyValueExpr)
					if !ok {
						continue
					}
					if id, ok := kv.Key.(*ast.Ident); ok && id.Name == "Type" {
						out(kv.Pos(), "condition", kv.Value, true)
					}
				}
			}
		case *ast.CallExpr:
			callee := calledFunc(n, info)
			if _, ok := callee.(*types.Builtin); ok {
				return true
			}
			helper := callee != nil && callee.Pkg() != nil && callee.Pkg().Path() == metaHelpers
			passes := false
			for _, arg := range n.Args {
				if tv, ok := info.Types[arg]; ok && conditionSlice(tv.Type) {
					passes = true
				}
			}
			if helper || passes {
				for _, arg := range n.Args {
					if _, _, ok := constantKey(arg, info, fixed); ok {
						out(n.Pos(), "condition", arg, false)
					}
				}
			}
		case *ast.BinaryExpr:
			if n.Op != token.EQL && n.Op != token.NEQ {
				return true
			}
			for _, pair := range [][2]ast.Expr{{n.X, n.Y}, {n.Y, n.X}} {
				sel, ok := ast.Unparen(pair[0]).(*ast.SelectorExpr)
				if !ok || sel.Sel.Name != "Type" {
					continue
				}
				if s := info.Selections[sel]; s != nil && s.Kind() == types.FieldVal && conditionType(s.Recv()) {
					out(n.Pos(), "condition", pair[1], false)
				}
			}
		}
		return true
	})
}

// jsonrpcRequests are the JSON-RPC request types whose Method field names
// the method a server was asked to run: sourcegraph/jsonrpc2's Request.
var jsonrpcRequests = map[string]bool{
	"github.com/sourcegraph/jsonrpc2.Request": true,
}

// requestMethod reports whether expr reads the Method field of a JSON-RPC
// request (req.Method).
func requestMethod(expr ast.Expr, info *types.Info) bool {
	sel, ok := ast.Unparen(expr).(*ast.SelectorExpr)
	if !ok || sel.Sel.Name != "Method" {
		return false
	}
	s := info.Selections[sel]
	return s != nil && s.Kind() == types.FieldVal && jsonrpcRequests[typeKey(s.Recv())]
}

// jsonrpcHandles emits a "jsonrpc_handle" fact for each JSON-RPC method a
// server dispatches on: a case of a switch on a request's Method field
// (switch req.Method { case "initialize": ... }), or a comparison of it
// with the method's name (req.Method == "shutdown"), the name a string
// constant the type checker folds or an unexported package variable only
// ever given one string. The fact is at the case or comparison.
func jsonrpcHandles(file *ast.File, info *types.Info, emit func(fact), where func(token.Pos) (string, int, int), fixed map[*types.Var]string) {
	out := func(pos token.Pos, name ast.Expr) {
		value, _, ok := constantKey(name, info, fixed)
		if !ok || value == "" {
			return
		}
		f := fact{Kind: "jsonrpc_handle", Key: value}
		f.File, f.Line, f.Column = where(pos)
		emit(f)
	}
	ast.Inspect(file, func(node ast.Node) bool {
		switch n := node.(type) {
		case *ast.SwitchStmt:
			if n.Tag == nil || !requestMethod(n.Tag, info) {
				return true
			}
			for _, stmt := range n.Body.List {
				if clause, ok := stmt.(*ast.CaseClause); ok {
					for _, value := range clause.List {
						out(clause.Pos(), value)
					}
				}
			}
		case *ast.BinaryExpr:
			if n.Op != token.EQL {
				return true
			}
			if requestMethod(n.X, info) {
				out(n.Pos(), n.Y)
			} else if requestMethod(n.Y, info) {
				out(n.Pos(), n.X)
			}
		}
		return true
	})
}

// listenArgument is the argument index of the address a standard library
// function listens on: net/http's ListenAndServe(addr, h) and
// ListenAndServeTLS(addr, ...), net's Listen(network, addr) and
// ListenPacket(network, addr), and (net.ListenConfig).Listen(ctx, network,
// addr).
var listenArgument = map[string]int{
	"net/http.ListenAndServe":       0,
	"net/http.ListenAndServeTLS":    0,
	"net.Listen":                    1,
	"net.ListenPacket":              1,
	"net.ListenConfig.Listen":       2,
	"net.ListenConfig.ListenPacket": 2,
}

// listenAddresses emits a "listen" fact for each address a program listens
// on, as the type checker resolves the standard library call or the
// net/http Server literal's Addr field, when the address folds to a
// string constant (or an unexported package variable given one string).
func listenAddresses(file *ast.File, info *types.Info, emit func(fact), where func(token.Pos) (string, int, int), fixed map[*types.Var]string) {
	out := func(pos token.Pos, expr ast.Expr) {
		value, _, ok := constantKey(expr, info, fixed)
		if !ok || value == "" {
			return
		}
		f := fact{Kind: "listen", Key: value}
		f.File, f.Line, f.Column = where(pos)
		emit(f)
	}
	ast.Inspect(file, func(node ast.Node) bool {
		switch n := node.(type) {
		case *ast.CallExpr:
			fn, ok := calledFunc(n, info).(*types.Func)
			if !ok || fn.Pkg() == nil {
				return true
			}
			name := fn.Pkg().Path() + "." + fn.Name()
			if sig, ok := fn.Type().(*types.Signature); ok && sig.Recv() != nil {
				recv := sig.Recv().Type()
				if p, ok := recv.(*types.Pointer); ok {
					recv = p.Elem()
				}
				if named, ok := types.Unalias(recv).(*types.Named); ok {
					name = fn.Pkg().Path() + "." + named.Obj().Name() + "." + fn.Name()
				}
			}
			if index, ok := listenArgument[name]; ok && index < len(n.Args) {
				out(n.Pos(), n.Args[index])
			}
		case *ast.CompositeLit:
			t := info.TypeOf(n)
			if p, ok := t.(*types.Pointer); ok {
				t = p.Elem()
			}
			named, ok := types.Unalias(t).(*types.Named)
			if !ok || named.Obj().Pkg() == nil || named.Obj().Pkg().Path() != "net/http" || named.Obj().Name() != "Server" {
				return true
			}
			for _, element := range n.Elts {
				if kv, ok := element.(*ast.KeyValueExpr); ok {
					if key, ok := kv.Key.(*ast.Ident); ok && key.Name == "Addr" {
						out(kv.Pos(), kv.Value)
					}
				}
			}
		}
		return true
	})
}

// instances emits an "instance" fact for each place the file instantiates
// a generic type or function declared outside the standard library
// (Repo[User], NewRepo[User](db), and instantiations go/types infers): the
// generic declaration (Type), its type arguments, and the declaration the
// place is written in (Method: a generic type, or a function, or for a
// method its receiver's base type), so that a type parameter passed on
// (Repo[T] inside Scoped[T]) can be followed to the places binding it.
func instances(file *ast.File, info *types.Info, emit func(fact), where func(token.Pos) (string, int, int), named func(types.Type) *namedType) {
	visit := func(owner string, node ast.Node) {
		ast.Inspect(node, func(n ast.Node) bool {
			id, ok := n.(*ast.Ident)
			if !ok {
				return true
			}
			instance, ok := info.Instances[id]
			if !ok || instance.TypeArgs == nil {
				return true
			}
			obj := info.Uses[id]
			if obj == nil {
				obj = info.Defs[id]
			}
			if obj == nil || obj.Pkg() == nil || !strings.Contains(strings.SplitN(obj.Pkg().Path(), "/", 2)[0], ".") {
				return true
			}
			out := fact{Kind: "instance", Type: &namedType{Package: obj.Pkg().Path(), Name: obj.Name()}, Method: owner}
			out.File, out.Line, out.Column = where(id.Pos())
			for i := 0; i < instance.TypeArgs.Len(); i++ {
				arg := instance.TypeArgs.At(i)
				inner := arg
				for {
					switch u := types.Unalias(inner).(type) {
					case *types.Pointer:
						inner = u.Elem()
						continue
					case *types.Slice:
						inner = u.Elem()
						continue
					case *types.Array:
						inner = u.Elem()
						continue
					}
					break
				}
				if tp, ok := types.Unalias(inner).(*types.TypeParam); ok {
					out.TypeArguments = append(out.TypeArguments, typeArgument{Parameter: tp.Obj().Name(), Index: tp.Index()})
				} else {
					out.TypeArguments = append(out.TypeArguments, typeArgument{Type: named(arg)})
				}
			}
			emit(out)
			return true
		})
	}
	for _, decl := range file.Decls {
		switch d := decl.(type) {
		case *ast.FuncDecl:
			owner := d.Name.Name
			if d.Recv != nil && len(d.Recv.List) == 1 {
				base := d.Recv.List[0].Type
				if star, ok := base.(*ast.StarExpr); ok {
					base = star.X
				}
				switch b := base.(type) {
				case *ast.IndexExpr:
					base = b.X
				case *ast.IndexListExpr:
					base = b.X
				}
				if id, ok := base.(*ast.Ident); ok {
					owner = id.Name
				}
			}
			visit(owner, d)
		case *ast.GenDecl:
			for _, spec := range d.Specs {
				if ts, ok := spec.(*ast.TypeSpec); ok {
					visit(ts.Name.Name, ts)
				} else {
					visit("", spec)
				}
			}
		}
	}
}

// typeParameter is the name of the type parameter t is, through pointers,
// slices and arrays; "" otherwise.
func typeParameter(t types.Type) string {
	for t != nil {
		switch u := types.Unalias(t).(type) {
		case *types.Pointer:
			t = u.Elem()
		case *types.Slice:
			t = u.Elem()
		case *types.Array:
			t = u.Elem()
		case *types.TypeParam:
			return u.Obj().Name()
		default:
			return ""
		}
	}
	return ""
}

// libraryEnv emits a "library_env" fact for each environment variable a
// package outside the module and the standard library reads in the code a
// call of one of its functions or methods runs (libraryPackage.reach), at
// the first such call in each function of the module (or each file,
// outside any function): the variable is read by the library code the call
// runs, as the module's own reads are. A package reads a variable where one
// of its own non-test files calls os.Getenv or os.LookupEnv with a constant
// string (a literal, or a constant the package declares); the files of the
// packages it imports in turn are not read.
// Value is the variable, Package the import path, Path where the package
// reads it (its file, relative to the package's directory, and line).
func libraryEnv(units []*checkedPackage, root, module string, emit func(fact), where func(token.Pos) (string, int, int)) {
	defer packageEnv(module, emit)
	readsOf := func(pkg *types.Package) *libraryPackage {
		path := pkg.Path()
		if strings.Contains(strings.SplitN(path, "/", 2)[0], ".") && !(module != "" && (path == module || strings.HasPrefix(path, module+"/"))) {
			if bp, err := build.Default.Import(path, root, build.FindOnly); err == nil {
				return libraryReads(path, bp.Dir, pkg.Name())
			}
		}
		return nil
	}
	for _, c := range units {
		for _, file := range c.files {
			// One fact per function (or the file) and package.
			done := map[string]bool{}
			var scope string
			visit := func(n ast.Node) bool {
				var obj types.Object
				switch x := n.(type) {
				case *ast.SelectorExpr:
					obj = c.info.Uses[x.Sel]
				default:
					return true
				}
				fn, ok := obj.(*types.Func)
				if !ok || fn.Pkg() == nil {
					return true
				}
				library := readsOf(fn.Pkg())
				if library == nil {
					return true
				}
				f, line, column := where(n.Pos())
				for _, r := range library.reach(libraryKey(fn)) {
					key := scope + "\x00" + fn.Pkg().Path() + "\x00" + r.name
					if done[key] {
						continue
					}
					done[key] = true
					emit(fact{Kind: "library_env", File: f, Line: line, Column: column, Package: fn.Pkg().Path(), Value: r.name, Path: r.at})
				}
				return true
			}
			for _, decl := range file.Decls {
				scope = ""
				if fd, ok := decl.(*ast.FuncDecl); ok {
					scope = fmt.Sprint(fd.Pos())
				}
				ast.Inspect(decl, visit)
			}
		}
	}
}

var modCacheDir *string

// modCache is the go command's module cache directory.
func modCache() string {
	if modCacheDir == nil {
		dir := os.Getenv("GOMODCACHE")
		if dir == "" {
			if out, err := exec.Command(filepath.Join(build.Default.GOROOT, "bin", "go"), "env", "GOMODCACHE").Output(); err == nil {
				dir = strings.TrimSpace(string(out))
			}
		}
		modCacheDir = &dir
	}
	return *modCacheDir
}

// listedDirs is the directory of each package `go list -deps` named (see
// resolveImports).
var listedDirs map[string]string

type libraryRead struct{ name, at string }

// libraryFunction is one function or method of a library package: the
// variables it reads and the functions of the package it calls.
type libraryFunction struct {
	reads []libraryRead
	calls []string
}

// libraryPackage is a library package's functions by key (libraryKey),
// and the variables it reads when it is loaded (init functions and
// package-level variables).
type libraryPackage struct {
	functions map[string]*libraryFunction
	loaded    []libraryRead
	reached   map[string][]libraryRead
}

// libraryKey is a function's key in its package: Name, or Type.Name for a
// method of Type.
func libraryKey(fn *types.Func) string {
	signature, ok := fn.Type().(*types.Signature)
	if !ok || signature.Recv() == nil {
		return fn.Name()
	}
	t := signature.Recv().Type()
	if pointer, ok := t.(*types.Pointer); ok {
		t = pointer.Elem()
	}
	if named, ok := t.(*types.Named); ok {
		return named.Obj().Name() + "." + fn.Name()
	}
	return ""
}

// reach is what the package loading reads and what the function key
// reaches through the calls its package makes: f() to the package's
// function f, recv.M() on the method's own receiver to the type's method M,
// T.M and (&T{}).M not followed. Calls into other packages and methods of
// other values (types the parser cannot tell) are not followed.
func (p *libraryPackage) reach(key string) []libraryRead {
	if p == nil {
		return nil
	}
	if found, ok := p.reached[key]; ok {
		return found
	}
	seen := map[string]bool{}
	names := map[string]bool{}
	var found []libraryRead
	add := func(reads []libraryRead) {
		for _, r := range reads {
			if !names[r.name] {
				names[r.name] = true
				found = append(found, r)
			}
		}
	}
	add(p.loaded)
	stack := []string{key}
	for len(stack) > 0 {
		current := stack[len(stack)-1]
		stack = stack[:len(stack)-1]
		if seen[current] {
			continue
		}
		seen[current] = true
		function := p.functions[current]
		if function == nil {
			continue
		}
		add(function.reads)
		stack = append(stack, function.calls...)
	}
	p.reached[key] = found
	return found
}

var libraryReadsCache = map[string]*libraryPackage{}

// libraryImporter imports a library package's dependencies when it is
// type-checked (libraryReads); nil leaves its calls resolved by name.
var libraryImporter types.Importer

// libraryNames is the package name libraryReads read each package as.
var libraryNames = map[string]string{}

// libraryReads is the package at dir (named name; "" for the name most of
// its files declare): the environment variables each of its functions and
// its loading read in its own non-test files with os.Getenv or
// os.LookupEnv and a constant name (a literal, or a constant the package
// declares), and the package's functions each calls. Only a library
// counts: a downloaded module (in the module cache) or a vendored copy, not
// a module of the repository.
func libraryReads(path, dir, name string) *libraryPackage {
	if found, ok := libraryReadsCache[path]; ok {
		return found
	}
	libraryReadsCache[path] = nil
	if dir == "" {
		return nil
	}
	inside := func(base string) bool {
		rel, err := filepath.Rel(base, dir)
		return base != "" && err == nil && rel != ".." && !strings.HasPrefix(rel, "../")
	}
	if !inside(modCache()) && !strings.Contains(filepath.ToSlash(dir), "/vendor/") {
		return nil
	}
	entries, _ := os.ReadDir(dir)
	fset := token.NewFileSet()
	byName := map[string][]*ast.File{}
	for _, entry := range entries {
		file := entry.Name()
		if entry.IsDir() || !strings.HasSuffix(file, ".go") || strings.HasSuffix(file, "_test.go") {
			continue
		}
		if match, err := build.Default.MatchFile(dir, file); err != nil || !match {
			continue
		}
		parsed, err := parser.ParseFile(fset, filepath.Join(dir, file), nil, parser.SkipObjectResolution)
		if err != nil {
			continue
		}
		byName[parsed.Name.Name] = append(byName[parsed.Name.Name], parsed)
	}
	if name == "" {
		for n, files := range byName {
			if len(files) > len(byName[name]) || (len(files) == len(byName[name]) && n < name) {
				name = n
			}
		}
	}
	libraryNames[path] = name
	files := byName[name]
	constants := map[string]string{}
	for _, file := range files {
		for _, decl := range file.Decls {
			gen, ok := decl.(*ast.GenDecl)
			if !ok || gen.Tok != token.CONST {
				continue
			}
			for _, spec := range gen.Specs {
				vs := spec.(*ast.ValueSpec)
				for i, ident := range vs.Names {
					if i < len(vs.Values) {
						if lit, ok := vs.Values[i].(*ast.BasicLit); ok && lit.Kind == token.STRING {
							if text, err := strconv.Unquote(lit.Value); err == nil {
								constants[ident.Name] = text
							}
						}
					}
				}
			}
		}
	}
	library := &libraryPackage{functions: map[string]*libraryFunction{}, reached: map[string][]libraryRead{}}
	hasReads := false
	// The package type-checked from source, so a call resolves to the
	// function or method it names: a method of a concrete type to that
	// method, an interface method to the methods of the package's types
	// that implement the interface. A call it cannot resolve goes by name
	// as below.
	looksUp := false
	for _, file := range files {
		ast.Inspect(file, func(n ast.Node) bool {
			if sel, ok := n.(*ast.SelectorExpr); ok && (sel.Sel.Name == "Getenv" || sel.Sel.Name == "LookupEnv") {
				looksUp = true
			}
			return !looksUp
		})
	}
	if !looksUp {
		return nil
	}
	var info *types.Info
	var local *types.Package
	if libraryImporter != nil && len(files) > 0 {
		info = &types.Info{Uses: map[*ast.Ident]types.Object{}, Selections: map[*ast.SelectorExpr]*types.Selection{}}
		conf := types.Config{Importer: libraryImporter, FakeImportC: true, Error: func(error) {}}
		local, _ = conf.Check(path, fset, files, info)
	}
	implementers := map[string][]string{}
	typedCall := func(fun ast.Expr) ([]string, bool) {
		if info == nil || local == nil {
			return nil, false
		}
		switch f := fun.(type) {
		case *ast.Ident:
			if fn, ok := info.Uses[f].(*types.Func); ok && fn.Pkg() == local {
				return []string{libraryKey(fn)}, true
			}
		case *ast.SelectorExpr:
			selection := info.Selections[f]
			if selection == nil || selection.Kind() == types.FieldVal {
				return nil, false
			}
			fn, ok := selection.Obj().(*types.Func)
			if !ok {
				return nil, false
			}
			iface, ok := selection.Recv().Underlying().(*types.Interface)
			if !ok {
				if fn.Pkg() != local {
					return nil, true
				}
				return []string{libraryKey(fn)}, true
			}
			cacheKey := types.TypeString(selection.Recv(), nil) + "." + fn.Name()
			if found, ok := implementers[cacheKey]; ok {
				return found, true
			}
			var found []string
			scope := local.Scope()
			for _, name := range scope.Names() {
				object, ok := scope.Lookup(name).(*types.TypeName)
				if !ok || types.IsInterface(object.Type()) {
					continue
				}
				if types.Implements(object.Type(), iface) || types.Implements(types.NewPointer(object.Type()), iface) {
					found = append(found, name+"."+fn.Name())
				}
			}
			implementers[cacheKey] = found
			return found, true
		}
		return nil, false
	}
	for _, file := range files {
		osName := ""
		for _, spec := range file.Imports {
			if spec.Path.Value == `"os"` {
				osName = "os"
				if spec.Name != nil {
					osName = spec.Name.Name
				}
			}
		}
		if osName == "_" || osName == "." {
			osName = ""
		}
		// reads are the lookups under n; calls the package functions it
		// calls, and the methods of recv (the method's receiver name) of
		// type owner.
		collect := func(n ast.Node, recv, owner string) ([]libraryRead, []string) {
			var reads []libraryRead
			var calls []string
			ast.Inspect(n, func(n ast.Node) bool {
				call, ok := n.(*ast.CallExpr)
				if !ok {
					return true
				}
				if keys, ok := typedCall(call.Fun); ok {
					calls = append(calls, keys...)
					return true
				}
				switch fun := call.Fun.(type) {
				case *ast.Ident:
					calls = append(calls, fun.Name)
				case *ast.SelectorExpr:
					x, ok := fun.X.(*ast.Ident)
					if !ok {
						return true
					}
					if recv != "" && x.Name == recv {
						calls = append(calls, owner+"."+fun.Sel.Name)
						return true
					}
					if osName == "" || x.Name != osName || (fun.Sel.Name != "Getenv" && fun.Sel.Name != "LookupEnv") || len(call.Args) == 0 {
						return true
					}
					variable := ""
					switch arg := call.Args[0].(type) {
					case *ast.BasicLit:
						if arg.Kind == token.STRING {
							variable, _ = strconv.Unquote(arg.Value)
						}
					case *ast.Ident:
						variable = constants[arg.Name]
					}
					if variable != "" {
						position := fset.Position(call.Pos())
						reads = append(reads, libraryRead{variable, fmt.Sprintf("%s:%d", filepath.Base(position.Filename), position.Line)})
						hasReads = true
					}
				}
				return true
			})
			return reads, calls
		}
		for _, decl := range file.Decls {
			switch d := decl.(type) {
			case *ast.FuncDecl:
				key, recv, owner := d.Name.Name, "", ""
				if d.Recv != nil && len(d.Recv.List) > 0 {
					t := d.Recv.List[0].Type
					if star, ok := t.(*ast.StarExpr); ok {
						t = star.X
					}
					switch x := t.(type) {
					case *ast.IndexExpr:
						t = x.X
					case *ast.IndexListExpr:
						t = x.X
					}
					ident, ok := t.(*ast.Ident)
					if !ok {
						continue
					}
					owner = ident.Name
					key = owner + "." + d.Name.Name
					if names := d.Recv.List[0].Names; len(names) > 0 {
						recv = names[0].Name
					}
				}
				if d.Body == nil {
					continue
				}
				reads, calls := collect(d.Body, recv, owner)
				if d.Recv == nil && d.Name.Name == "init" {
					library.loaded = append(library.loaded, reads...)
					continue
				}
				function := library.functions[key]
				if function == nil {
					function = &libraryFunction{}
					library.functions[key] = function
				}
				function.reads = append(function.reads, reads...)
				function.calls = append(function.calls, calls...)
			case *ast.GenDecl:
				if d.Tok == token.VAR {
					reads, _ := collect(d, "", "")
					library.loaded = append(library.loaded, reads...)
				}
			}
		}
	}
	if !hasReads {
		return nil
	}
	libraryReadsCache[path] = library
	return library
}

// packageEnv emits a "package_env" fact for each variable each exported
// function of each library package the module (and its tests) imports
// reaches (libraryPackage.reach), with the function in Method ("" for what
// loading the package reads) and the package's name in Declared, so a call
// written in a file the type checker did not check names it too.
func packageEnv(module string, emit func(fact)) {
	paths := make([]string, 0, len(listedDirs))
	for path := range listedDirs {
		paths = append(paths, path)
	}
	sort.Strings(paths)
	for _, path := range paths {
		if !strings.Contains(strings.SplitN(path, "/", 2)[0], ".") {
			continue
		}
		if module != "" && (path == module || strings.HasPrefix(path, module+"/")) {
			continue
		}
		library := libraryReads(path, listedDirs[path], "")
		if library == nil {
			continue
		}
		name := libraryNames[path]
		for _, r := range library.reach("") {
			emit(fact{Kind: "package_env", Package: path, Declared: name, Value: r.name, Path: r.at})
		}
		keys := make([]string, 0, len(library.functions))
		for key := range library.functions {
			if !strings.Contains(key, ".") && ast.IsExported(key) {
				keys = append(keys, key)
			}
		}
		sort.Strings(keys)
		for _, key := range keys {
			for _, r := range library.reach(key) {
				emit(fact{Kind: "package_env", Package: path, Declared: name, Method: key, Value: r.name, Path: r.at})
			}
		}
	}
}

// callSite is a call of a module function, with the type information of
// its file.
type callSite struct {
	call *ast.CallExpr
	info *types.Info
}

// calledAt maps each module function to its static calls in the module,
// and paramOf each of its parameters to the function and position
// (indexCalls).
var calledAt = map[*types.Func][]callSite{}

type paramPlace struct {
	fn    *types.Func
	index int
}

var paramOf = map[*types.Var]paramPlace{}

// valued holds the module functions used as values (not every call of
// them is a static call).
var valued = map[*types.Func]bool{}

// indexCalls records the module's static calls of its functions and the
// parameters of its functions, for paramField.
func indexCalls(files []*ast.File, info *types.Info, fset *token.FileSet) {
	for _, file := range files {
		test := strings.HasSuffix(fset.Position(file.Pos()).Filename, "_test.go")
		ast.Inspect(file, func(n ast.Node) bool {
			switch x := n.(type) {
			case *ast.FuncDecl:
				fn, ok := info.Defs[x.Name].(*types.Func)
				if !ok {
					return true
				}
				sig := fn.Type().(*types.Signature)
				for i := 0; i < sig.Params().Len(); i++ {
					paramOf[sig.Params().At(i)] = paramPlace{fn, i}
				}
			case *ast.CallExpr:
				var fn *types.Func
				switch fun := ast.Unparen(x.Fun).(type) {
				case *ast.Ident:
					fn, _ = info.Uses[fun].(*types.Func)
				case *ast.SelectorExpr:
					if selection := info.Selections[fun]; selection != nil {
						if selection.Kind() == types.MethodVal && !types.IsInterface(selection.Recv()) {
							fn, _ = selection.Obj().(*types.Func)
						}
					} else {
						fn, _ = info.Uses[fun.Sel].(*types.Func)
					}
				}
				if fn != nil && !test {
					// Tests' calls are not what the code is given when
					// it runs.
					fn = fn.Origin()
					calledAt[fn] = append(calledAt[fn], callSite{x, info})
				}
			}
			return true
		})
		called := map[*ast.Ident]bool{}
		ast.Inspect(file, func(n ast.Node) bool {
			if call, ok := n.(*ast.CallExpr); ok {
				switch fun := ast.Unparen(call.Fun).(type) {
				case *ast.Ident:
					called[fun] = true
				case *ast.SelectorExpr:
					called[fun.Sel] = true
				}
			}
			return true
		})
		for id, obj := range info.Uses {
			if fn, ok := obj.(*types.Func); ok && !called[id] && id.Pos() >= file.Pos() && id.Pos() <= file.End() {
				valued[fn.Origin()] = true
			}
		}
	}
}

// paramField is the texts field name of struct parameter p holds: what
// each of the module's calls of p's function passes there, a composite
// literal of the struct (an element left out is the empty string), or a
// parameter of the caller, followed the same way through the caller's
// calls. A caller the module never calls adds nothing. Unknown when no
// call gives a value, a function on the way is used as a value (not every
// call is static), or any call passes something else.
func paramField(p *types.Var, name string, depth int) value {
	texts, ok := paramTexts(p, name, depth)
	if !ok || len(texts) == 0 {
		return unknown
	}
	return known(texts...)
}

// paramTexts gives the texts of parameter p (of its field name, when name
// is not empty) over the module's calls of its function, ok false when one
// is not known; no texts when nothing calls the function.
func paramTexts(p *types.Var, name string, depth int) ([]string, bool) {
	place, ok := paramOf[p]
	if !ok || depth > 8 || valued[place.fn] {
		return nil, false
	}
	sig := place.fn.Type().(*types.Signature)
	if sig.Variadic() && place.index == sig.Params().Len()-1 {
		return nil, false
	}
	position := -1
	if name != "" {
		t := p.Type()
		if ptr, ok := t.Underlying().(*types.Pointer); ok {
			t = ptr.Elem()
		}
		st, ok := t.Underlying().(*types.Struct)
		if !ok {
			return nil, false
		}
		for i := 0; i < st.NumFields(); i++ {
			if st.Field(i).Name() == name {
				position = i
			}
		}
		if position < 0 || !isString(st.Field(position).Type()) {
			return nil, false
		}
	} else if !isString(p.Type()) {
		return nil, false
	}
	sites := calledAt[place.fn]
	if len(sites) > 32 {
		return nil, false
	}
	var found []string
	for _, site := range sites {
		if place.index >= len(site.call.Args) || site.call.Ellipsis.IsValid() {
			return nil, false
		}
		// The texts of an expression at this call: a parameter of the
		// caller is what the caller's calls give it.
		dead := false
		at := func(e ast.Expr) ([]string, bool) {
			v := valueOf(e, site.info, func(id *ast.Ident) (value, bool) {
				v, ok := site.info.Uses[id].(*types.Var)
				if !ok {
					return unknown, false
				}
				texts, ok := paramTexts(v, "", depth+1)
				if !ok {
					return unknown, false
				}
				if len(texts) == 0 {
					dead = true
					return known(""), true
				}
				return known(texts...), true
			}, depth+1)
			return v.texts, v.known
		}
		arg := ast.Unparen(site.call.Args[place.index])
		var got []string
		ok := true
		if name == "" {
			got, ok = at(arg)
		} else {
			if u, isAddress := arg.(*ast.UnaryExpr); isAddress && u.Op == token.AND {
				arg = ast.Unparen(u.X)
			}
			switch x := arg.(type) {
			case *ast.CompositeLit:
				got = []string{""}
				for i, element := range x.Elts {
					if kv, isKeyed := element.(*ast.KeyValueExpr); isKeyed {
						if key, isName := kv.Key.(*ast.Ident); isName && key.Name == name {
							got, ok = at(kv.Value)
						}
					} else if i == position {
						got, ok = at(element)
					}
				}
			case *ast.Ident:
				v, isVar := site.info.Uses[x].(*types.Var)
				if !isVar {
					return nil, false
				}
				got, ok = paramTexts(v, name, depth+1)
			default:
				return nil, false
			}
		}
		if !ok {
			return nil, false
		}
		if !dead {
			found = append(found, got...)
		}
	}
	return found, true
}

// scopedFields emits a "scoped" fact for a method that sets fields of its
// receiver from its parameters and then calls a func parameter (a group
// that sets the prefix and middleware for the routes its callback
// registers, then puts them back): the parts each field is set to, before
// the first call of the func parameter.
func scopedFields(fd *ast.FuncDecl, sig *types.Signature, info *types.Info, index map[types.Object]int, objectRef func(types.Object) string, partsOf func(ast.Expr, int) []part, callee string, emit func(fact)) {
	if fd.Recv == nil || len(fd.Recv.List) != 1 || len(fd.Recv.List[0].Names) != 1 {
		return
	}
	receiver := info.Defs[fd.Recv.List[0].Names[0]]
	if receiver == nil {
		return
	}
	callback, at := -1, token.NoPos
	ast.Inspect(fd.Body, func(n ast.Node) bool {
		call, ok := n.(*ast.CallExpr)
		if !ok || callback >= 0 {
			return callback < 0
		}
		id, ok := ast.Unparen(call.Fun).(*ast.Ident)
		if !ok {
			return true
		}
		if i, ok := index[info.Uses[id]]; ok {
			if _, ok := sig.Params().At(i).Type().Underlying().(*types.Signature); ok {
				callback, at = i, call.Pos()
			}
		}
		return true
	})
	if callback < 0 {
		return
	}
	out := fact{Kind: "scoped", Callee: callee, CallbackParam: callback}
	for _, stmt := range fd.Body.List {
		if stmt.Pos() >= at {
			break
		}
		assign, ok := stmt.(*ast.AssignStmt)
		if !ok || len(assign.Lhs) != 1 || len(assign.Rhs) != 1 {
			continue
		}
		selector, ok := ast.Unparen(assign.Lhs[0]).(*ast.SelectorExpr)
		if !ok {
			continue
		}
		if id, ok := ast.Unparen(selector.X).(*ast.Ident); !ok || info.Uses[id] != receiver {
			continue
		}
		selection := info.Selections[selector]
		if selection == nil || selection.Kind() != types.FieldVal || paramKind(selection.Obj().Type()) == "" {
			continue
		}
		ref := objectRef(selection.Obj())
		if ref == "" {
			continue
		}
		var parts []part
		switch assign.Tok {
		case token.ADD_ASSIGN:
			parts = append([]part{{Kind: "f", Value: ref}}, partsOf(assign.Rhs[0], 0)...)
		case token.ASSIGN:
			parts = partsOf(assign.Rhs[0], 0)
		default:
			continue
		}
		out.Record = append(out.Record, recordField{ref, parts})
	}
	if len(out.Record) > 0 {
		emit(out)
	}
}

// fieldReads emits a "field_reads" fact for a method: the fields of its
// receiver it reads (route-shaped: strings or handlers) and the methods it
// calls on its receiver, so the fields a route registration reads through
// its helpers are known.
func fieldReads(fd *ast.FuncDecl, info *types.Info, objectRef func(types.Object) string, functionRef func(*types.Func) string, callee string, emit func(fact)) {
	if fd.Recv == nil || len(fd.Recv.List) != 1 || len(fd.Recv.List[0].Names) != 1 {
		return
	}
	receiver := info.Defs[fd.Recv.List[0].Names[0]]
	if receiver == nil {
		return
	}
	written := map[ast.Expr]bool{}
	ast.Inspect(fd.Body, func(n ast.Node) bool {
		if a, ok := n.(*ast.AssignStmt); ok && a.Tok == token.ASSIGN {
			for _, left := range a.Lhs {
				written[ast.Unparen(left)] = true
			}
		}
		return true
	})
	out := fact{Kind: "field_reads", Callee: callee}
	seen := map[string]bool{}
	ast.Inspect(fd.Body, func(n ast.Node) bool {
		selector, ok := n.(*ast.SelectorExpr)
		if !ok || written[selector] {
			return true
		}
		if id, ok := ast.Unparen(selector.X).(*ast.Ident); !ok || info.Uses[id] != receiver {
			return true
		}
		selection := info.Selections[selector]
		if selection == nil {
			return true
		}
		var ref string
		switch selection.Kind() {
		case types.FieldVal:
			if paramKind(selection.Obj().Type()) == "" {
				return true
			}
			if ref = objectRef(selection.Obj()); ref != "" && !seen[ref] {
				out.ReadFields = append(out.ReadFields, ref)
			}
		case types.MethodVal:
			if m, ok := selection.Obj().(*types.Func); ok {
				if ref = functionRef(m); ref != "" && !seen[ref] {
					out.Methods = append(out.Methods, ref)
				}
			}
		}
		seen[ref] = true
		return true
	})
	if len(out.ReadFields) > 0 || len(out.Methods) > 0 {
		emit(out)
	}
}

// -- Go templates -------------------------------------------------------------

// templateSuffixes are the file suffixes Go templates are kept under.
var templateSuffixes = []string{".html", ".htm", ".tmpl", ".gohtml", ".tpl", ".gotmpl", ".gotxt"}

// templateFile is one template file of the module, parsed with the
// delimiters that read it.
type templateFile struct {
	rel   string
	text  string
	trees map[string]*parse.Tree
}

// templateSite is a call in the module's code: the call, its package's
// type information and the function it is written in.
type templateSite struct {
	call *ast.CallExpr
	info *types.Info
	in   *types.Func
}

// templateData is what a template runs with: a type, and for a map
// literal of string keys, the type of each key's value.
type templateData struct {
	t       types.Type
	entries map[string]types.Type
}

// templateExecution is a template the module's code runs and the data it
// runs it with: the template's name ("" for the root of its set) and the
// files of the set it is looked up in (nil when not known: every file).
type templateExecution struct {
	name  string
	files map[string]bool
	data  templateData
	// at is the call that names the template (ExecuteTemplate) or hands
	// it its data (Execute), outermost through the module's functions.
	at token.Pos
}

func isTemplateType(t types.Type) bool {
	if p, ok := t.(*types.Pointer); ok {
		t = p.Elem()
	}
	n, ok := t.(*types.Named)
	if !ok || n.Obj().Pkg() == nil || n.Obj().Name() != "Template" {
		return false
	}
	path := n.Obj().Pkg().Path()
	return path == "html/template" || path == "text/template"
}

// templateMethod is the method of html/template's or text/template's
// Template a call runs, or "".
func templateMethod(call *ast.CallExpr, info *types.Info) string {
	fn := calleeFunc(call, info)
	if fn == nil {
		return ""
	}
	sig, ok := fn.Type().(*types.Signature)
	if !ok || sig.Recv() == nil || !isTemplateType(sig.Recv().Type()) {
		return ""
	}
	return fn.Name()
}

// templateReads reports the struct fields the module's Go template files
// read from the data the module's code executes them with.
//
// A template runs where code calls Execute or ExecuteTemplate on an
// html/template or text/template Template. The template's name and its
// data are the call's arguments, followed through the parameters of the
// module's functions to what their callers pass (a helper such as
// render(w, name, data)), a few calls up. The data's type is the
// argument's type, or for a map literal with string keys (held in a local,
// with its later m["key"] = v writes), each key's value type. The template
// set is the one the receiver was parsed into (template.Must, New(name),
// ParseFS, ParseFiles and ParseGlob with constant patterns, Delims), else
// every template file of the module. Each file is parsed with Go's own
// template parser (text/template/parse), with the delimiters the module's
// Delims calls give or the default ones, whichever reads it. A field chain
// (.A.B, $.A, $x.A) is resolved against the data's type with go/types,
// through range, with and template calls, which set the dot.
func templateReads(units []*checkedPackage, root string, emit func(fact), where func(token.Pos) (string, int, int), named func(types.Type) *namedType) {
	callers := map[string][]templateSite{}
	bodies := map[string]*ast.FuncDecl{}
	infos := map[string]*types.Info{}
	assigned := map[string][]templateSite{}
	var executions []templateSite
	delims := [][2]string{{"{{", "}}"}}
	seenDelims := map[[2]string]bool{{"{{", "}}"}: true}
	for _, c := range units {
		for _, file := range c.files {
			for _, decl := range file.Decls {
				fd, ok := decl.(*ast.FuncDecl)
				var in *types.Func
				if ok {
					in, _ = c.info.Defs[fd.Name].(*types.Func)
					if in != nil {
						bodies[objectKey(in)] = fd
						infos[objectKey(in)] = c.info
					}
				}
				ast.Inspect(decl, func(n ast.Node) bool {
					switch n := n.(type) {
					case *ast.CallExpr:
						if fn := calleeFunc(n, c.info); fn != nil {
							callers[objectKey(fn.Origin())] = append(callers[objectKey(fn.Origin())], templateSite{n, c.info, in})
						}
						switch templateMethod(n, c.info) {
						case "Execute", "ExecuteTemplate":
							executions = append(executions, templateSite{n, c.info, in})
						case "Delims":
							if len(n.Args) == 2 {
								l, lok := constantString(n.Args[0], c.info)
								r, rok := constantString(n.Args[1], c.info)
								pair := [2]string{l, r}
								if lok && rok && l != "" && r != "" && !seenDelims[pair] {
									seenDelims[pair] = true
									delims = append(delims, pair)
								}
							}
						}
					case *ast.AssignStmt:
						for i, lhs := range n.Lhs {
							key := templateKey(lhs, c.info)
							if key == "" {
								continue
							}
							rhs := n.Rhs[0]
							if len(n.Rhs) == len(n.Lhs) {
								rhs = n.Rhs[i]
							}
							if call, ok := ast.Unparen(rhs).(*ast.CallExpr); ok {
								assigned[key] = append(assigned[key], templateSite{call, c.info, in})
							}
						}
					case *ast.ValueSpec:
						for i, id := range n.Names {
							key := templateKey(id, c.info)
							if key == "" || len(n.Values) == 0 {
								continue
							}
							rhs := n.Values[0]
							if len(n.Values) == len(n.Names) {
								rhs = n.Values[i]
							}
							if call, ok := ast.Unparen(rhs).(*ast.CallExpr); ok {
								assigned[key] = append(assigned[key], templateSite{call, c.info, in})
							}
						}
					}
					return true
				})
			}
		}
	}
	if len(executions) == 0 {
		return
	}
	files := readTemplateFiles(root, delims)
	if len(files) == 0 {
		return
	}
	resolver := &templateResolver{assigned, bodies, infos, files}
	var runs []templateExecution
	for _, site := range executions {
		method := templateMethod(site.call, site.info)
		receiver := ast.Expr(nil)
		if sel, ok := ast.Unparen(site.call.Fun).(*ast.SelectorExpr); ok {
			receiver = sel.X
		}
		set, rootName := resolver.set(receiver, site.info, nil, nil, 0)
		if method == "ExecuteTemplate" {
			if len(site.call.Args) < 3 {
				continue
			}
			// The name and the data are followed up together, so each caller
			// pairs the template it names with the data it hands over.
			for _, pair := range argumentsAt(site, []int{1, 2}, callers, 0) {
				name, ok := constantString(pair[0].call.Args[pair[0].index], pair[0].info)
				if !ok {
					continue
				}
				if data, ok := templateDataOf(pair[1].call.Args[pair[1].index], pair[1].info, bodies[objectKey(pair[1].in)]); ok {
					runs = append(runs, templateExecution{name, set, data, pair[0].call.Pos()})
				}
			}
			continue
		}
		if len(site.call.Args) < 2 || rootName == "" {
			continue
		}
		for _, pair := range argumentsAt(site, []int{1}, callers, 0) {
			if data, ok := templateDataOf(pair[0].call.Args[pair[0].index], pair[0].info, bodies[objectKey(pair[0].in)]); ok {
				runs = append(runs, templateExecution{rootName, set, data, pair[0].call.Pos()})
			}
		}
	}
	seen := map[string]bool{}
	for _, run := range runs {
		for _, file := range files {
			if run.files != nil && !run.files[file.rel] {
				continue
			}
			tree := file.trees[run.name]
			if tree == nil {
				continue
			}
			w := &templateWalker{
				files: files, set: run.files, file: file, data: run.data,
				emit: emit, where: where, named: named, seen: seen, visited: map[string]bool{},
				walked: map[string]bool{},
			}
			w.tree(tree, file, run.data.t, true)
			// The call runs the template's file and every file whose
			// templates it calls, with the data it hands over.
			if at, line, column := where(run.at); at != "" {
				for _, f := range files {
					key := fmt.Sprintf("execute:%s:%d:%d:%s", at, line, column, f.rel)
					if w.walked[f.rel] && !seen[key] {
						seen[key] = true
						emit(fact{Kind: "template_execute", File: at, Line: line, Column: column, Path: f.rel})
					}
				}
			}
		}
	}
}

// constantString is the string constant an expression is, if any.
func constantString(e ast.Expr, info *types.Info) (string, bool) {
	tv, ok := info.Types[e]
	if !ok || tv.Value == nil || tv.Value.Kind() != constant.String {
		return "", false
	}
	return constant.StringVal(tv.Value), true
}

// templateArgument is an argument of a call: the call, which argument,
// and where the call is written.
type templateArgument struct {
	call  *ast.CallExpr
	index int
	info  *types.Info
	in    *types.Func
}

// argumentsAt is the arguments at indexes of site's call. Where one is a
// parameter of the function the call is written in, it is taken from each
// of the module's callers of that function instead (a few calls up), and
// the others with it, so every result holds the arguments one chain of
// calls gives together.
func argumentsAt(site templateSite, indexes []int, callers map[string][]templateSite, depth int) [][]templateArgument {
	here := make([]templateArgument, len(indexes))
	for i, index := range indexes {
		here[i] = templateArgument{site.call, index, site.info, site.in}
	}
	if site.in == nil || depth > 3 {
		return [][]templateArgument{here}
	}
	sig, _ := site.in.Type().(*types.Signature)
	if sig == nil {
		return [][]templateArgument{here}
	}
	// up[i] is the caller's argument index for indexes[i], or -1 where the
	// argument is settled here.
	up := make([]int, len(indexes))
	climbing := false
	for i, index := range indexes {
		up[i] = -1
		if index >= len(site.call.Args) {
			continue
		}
		id, ok := ast.Unparen(site.call.Args[index]).(*ast.Ident)
		if !ok {
			continue
		}
		param, _ := site.info.Uses[id].(*types.Var)
		for p := 0; param != nil && p < sig.Params().Len(); p++ {
			if sig.Params().At(p) == param && !(sig.Variadic() && p == sig.Params().Len()-1) {
				up[i] = p
				climbing = true
			}
		}
	}
	if !climbing {
		return [][]templateArgument{here}
	}
	var found [][]templateArgument
	for _, caller := range callers[objectKey(site.in)] {
		var wanted []int
		for _, p := range up {
			if p >= 0 {
				if p >= len(caller.call.Args) {
					wanted = nil
					break
				}
				wanted = append(wanted, p)
			}
		}
		if len(wanted) == 0 {
			continue
		}
		for _, above := range argumentsAt(caller, wanted, callers, depth+1) {
			pair := make([]templateArgument, len(indexes))
			next := 0
			for i, p := range up {
				if p >= 0 {
					pair[i] = above[next]
					next++
				} else {
					pair[i] = here[i]
				}
			}
			found = append(found, pair)
		}
	}
	if len(found) == 0 {
		return [][]templateArgument{here}
	}
	return found
}

// templateDataOf is the data an expression gives a template: its type,
// and the keys of a map literal of string keys (the expression itself, or
// a local of fn it is assigned to, with that local's later m["k"] = v).
func templateDataOf(e ast.Expr, info *types.Info, fn *ast.FuncDecl) (templateData, bool) {
	e = ast.Unparen(e)
	if u, ok := e.(*ast.UnaryExpr); ok && u.Op == token.AND {
		e = ast.Unparen(u.X)
	}
	t := info.TypeOf(e)
	if t == nil {
		return templateData{}, false
	}
	data := templateData{t: t}
	var literals []*ast.CompositeLit
	var local *types.Var
	switch x := e.(type) {
	case *ast.CompositeLit:
		literals = append(literals, x)
	case *ast.Ident:
		local, _ = info.Uses[x].(*types.Var)
	}
	if local != nil && fn != nil && fn.Body != nil {
		ast.Inspect(fn.Body, func(n ast.Node) bool {
			switch n := n.(type) {
			case *ast.AssignStmt:
				for i, lhs := range n.Lhs {
					if i >= len(n.Rhs) {
						break
					}
					switch l := lhs.(type) {
					case *ast.Ident:
						if info.ObjectOf(l) == local {
							if lit, ok := ast.Unparen(n.Rhs[i]).(*ast.CompositeLit); ok {
								literals = append(literals, lit)
							}
						}
					case *ast.IndexExpr:
						if id, ok := ast.Unparen(l.X).(*ast.Ident); ok && info.ObjectOf(id) == local {
							if key, ok := constantString(l.Index, info); ok {
								if data.entries == nil {
									data.entries = map[string]types.Type{}
								}
								data.entries[key] = info.TypeOf(n.Rhs[i])
							}
						}
					}
				}
			case *ast.ValueSpec:
				for i, id := range n.Names {
					if info.Defs[id] == local && i < len(n.Values) {
						if lit, ok := ast.Unparen(n.Values[i]).(*ast.CompositeLit); ok {
							literals = append(literals, lit)
						}
					}
				}
			}
			return true
		})
	}
	for _, lit := range literals {
		m, ok := info.TypeOf(lit).Underlying().(*types.Map)
		if !ok {
			if len(literals) == 1 {
				data.t = info.TypeOf(lit)
			}
			continue
		}
		if b, ok := m.Key().Underlying().(*types.Basic); !ok || b.Info()&types.IsString == 0 {
			continue
		}
		for _, elt := range lit.Elts {
			kv, ok := elt.(*ast.KeyValueExpr)
			if !ok {
				continue
			}
			key, ok := constantString(kv.Key, info)
			if !ok {
				continue
			}
			if data.entries == nil {
				data.entries = map[string]types.Type{}
			}
			data.entries[key] = info.TypeOf(kv.Value)
		}
	}
	if _, isInterface := data.t.Underlying().(*types.Interface); isInterface && data.entries == nil {
		return templateData{}, false
	}
	return data, true
}

// templateBound is what a parameter of a function being followed into
// stands for: the call's argument (every argument from there on for a
// variadic parameter), read where the call is written.
type templateBound struct {
	args []ast.Expr
	info *types.Info
	env  map[*types.Var]templateBound
}

// templateResolver follows a Template expression back to how it was built.
type templateResolver struct {
	assigned map[string][]templateSite
	bodies   map[string]*ast.FuncDecl
	infos    map[string]*types.Info
	files    []*templateFile
}

// templateKey names what an assignment's left side or an expression reads:
// a package variable, a local (by object), or a struct field.
func templateKey(e ast.Expr, info *types.Info) string {
	switch x := ast.Unparen(e).(type) {
	case *ast.Ident:
		v, _ := info.ObjectOf(x).(*types.Var)
		if v == nil || v.Pkg() == nil {
			return ""
		}
		if v.Parent() == v.Pkg().Scope() {
			return objectKey(v)
		}
		return fmt.Sprintf("local %p", v)
	case *ast.SelectorExpr:
		if v, _ := info.ObjectOf(x.Sel).(*types.Var); v != nil && v.IsField() && v.Pkg() != nil {
			return "field " + v.Pkg().Path() + "." + v.Name()
		}
		if _, isPackage := info.Uses[plainIdent(x.X)].(*types.PkgName); isPackage {
			return templateKey(x.Sel, info)
		}
	}
	return ""
}

// text is the string an expression holds: a constant, or a parameter of a
// function being followed into, read at its call.
func (r *templateResolver) text(e ast.Expr, info *types.Info, env map[*types.Var]templateBound) (string, bool) {
	if text, ok := constantString(e, info); ok {
		return text, true
	}
	switch x := ast.Unparen(e).(type) {
	case *ast.Ident:
		if v, _ := info.Uses[x].(*types.Var); v != nil {
			if b, ok := env[v]; ok && len(b.args) == 1 {
				if _, variadic := v.Type().(*types.Slice); !variadic {
					return r.text(b.args[0], b.info, b.env)
				}
			}
		}
	case *ast.IndexExpr:
		v, _ := info.Uses[plainIdent(x.X)].(*types.Var)
		b, ok := env[v]
		index := info.Types[x.Index].Value
		if ok && index != nil && index.Kind() == constant.Int {
			if k, exact := constant.Int64Val(index); exact && k >= 0 && int(k) < len(b.args) {
				return r.text(b.args[k], b.info, b.env)
			}
		}
	}
	return "", false
}

// set is the files a Template expression was parsed from (nil when not
// known) and the name of its root template ("" when not known). hints are
// the strings handed to the module functions followed into on the way: when
// a parse call's file names are computed, those strings name the files.
func (r *templateResolver) set(e ast.Expr, info *types.Info, env map[*types.Var]templateBound, hints []string, depth int) (map[string]bool, string) {
	if e == nil || depth > 6 {
		return nil, ""
	}
	switch x := ast.Unparen(e).(type) {
	case *ast.Ident, *ast.SelectorExpr:
		sites := r.assigned[templateKey(x, info)]
		if len(sites) != 1 {
			return nil, ""
		}
		return r.set(sites[0].call, sites[0].info, env, hints, depth+1)
	case *ast.CallExpr:
		fn := calleeFunc(x, info)
		if fn == nil {
			return nil, ""
		}
		if fn.Pkg() == nil || (fn.Pkg().Path() != "html/template" && fn.Pkg().Path() != "text/template") {
			return r.through(x, fn, info, env, hints, depth)
		}
		// template.Must(t, err) is t; so is template.Must(parse call).
		if fn.Name() == "Must" && len(x.Args) > 0 {
			return r.set(x.Args[0], info, env, hints, depth+1)
		}
		var receiver ast.Expr
		if sel, ok := ast.Unparen(x.Fun).(*ast.SelectorExpr); ok {
			if _, isPackage := info.Uses[plainIdent(sel.X)].(*types.PkgName); !isPackage {
				receiver = sel.X
			}
		}
		set, name := map[string]bool(nil), ""
		if receiver != nil {
			set, name = r.set(receiver, info, env, hints, depth+1)
		}
		var patterns []ast.Expr
		switch fn.Name() {
		case "New":
			if len(x.Args) == 1 && name == "" {
				name, _ = r.text(x.Args[0], info, env)
			}
			return set, name
		case "ParseFiles", "ParseGlob":
			patterns = x.Args
		case "ParseFS":
			if len(x.Args) > 1 {
				patterns = x.Args[1:]
			}
		default:
			return set, name
		}
		var texts []string
		for _, p := range patterns {
			text, ok := r.text(p, info, env)
			if !ok {
				texts = hints
				break
			}
			texts = append(texts, text)
		}
		added := map[string]bool{}
		first := ""
		for _, text := range texts {
			for _, f := range r.files {
				if templatePatternMatches(text, f.rel) {
					added[f.rel] = true
				}
			}
			if first == "" && !strings.ContainsAny(text, "*?[") {
				first = pathpkg.Base(text)
			}
		}
		if len(added) == 0 {
			return nil, name
		}
		if set == nil {
			set = map[string]bool{}
		}
		for f := range added {
			set[f] = true
		}
		if name == "" {
			name = first
		}
		return set, name
	}
	return nil, ""
}

// through follows a call of a module function into what it returns, with
// its parameters bound to the call's arguments.
func (r *templateResolver) through(call *ast.CallExpr, fn *types.Func, info *types.Info, env map[*types.Var]templateBound, hints []string, depth int) (map[string]bool, string) {
	key := objectKey(fn.Origin())
	body, inner := r.bodies[key], r.infos[key]
	if body == nil || body.Body == nil || inner == nil {
		return nil, ""
	}
	def, _ := inner.Defs[body.Name].(*types.Func)
	if def == nil {
		return nil, ""
	}
	sig := def.Type().(*types.Signature)
	bound := map[*types.Var]templateBound{}
	var passed []string
	for i := 0; i < sig.Params().Len(); i++ {
		var args []ast.Expr
		switch {
		case sig.Variadic() && i == sig.Params().Len()-1 && call.Ellipsis == token.NoPos:
			if i < len(call.Args) {
				args = call.Args[i:]
			}
		case i < len(call.Args):
			args = call.Args[i : i+1]
		}
		bound[sig.Params().At(i)] = templateBound{args, info, env}
		for _, a := range args {
			if text, ok := r.text(a, info, env); ok {
				passed = append(passed, text)
			}
		}
	}
	if len(passed) > 0 {
		hints = passed
	}
	var set map[string]bool
	name := ""
	ast.Inspect(body.Body, func(n ast.Node) bool {
		switch n := n.(type) {
		case *ast.FuncLit:
			return false
		case *ast.ReturnStmt:
			if len(n.Results) > 0 && set == nil {
				set, name = r.set(n.Results[0], inner, bound, hints, depth+1)
			}
		}
		return true
	})
	return set, name
}

func plainIdent(e ast.Expr) *ast.Ident {
	id, _ := ast.Unparen(e).(*ast.Ident)
	return id
}

// templatePatternMatches says whether a file of the module (rel) is one a
// ParseFiles, ParseGlob or ParseFS pattern names: the pattern matches the
// path's last segments (an embedded file system or the working directory
// is rooted somewhere in the module).
func templatePatternMatches(pattern, rel string) bool {
	pattern = strings.TrimPrefix(pathpkg.Clean(filepath.ToSlash(pattern)), "./")
	want := strings.Count(pattern, "/") + 1
	parts := strings.Split(rel, "/")
	if want > len(parts) {
		return false
	}
	ok, _ := pathpkg.Match(pattern, strings.Join(parts[len(parts)-want:], "/"))
	return ok
}

// readTemplateFiles parses each template file of the module with each pair
// of delimiters, keeping the parse that reads it with the most actions.
func readTemplateFiles(root string, delims [][2]string) []*templateFile {
	var found []*templateFile
	filepath.WalkDir(root, func(path string, entry fs.DirEntry, err error) error {
		if err != nil {
			return nil
		}
		if entry.IsDir() {
			if path != root && (ignored(entry.Name()) || entry.Name() == "node_modules") {
				return filepath.SkipDir
			}
			if path != root {
				if _, err := os.Stat(filepath.Join(path, "go.mod")); err == nil {
					return filepath.SkipDir
				}
			}
			return nil
		}
		suffixed := false
		for _, s := range templateSuffixes {
			if strings.HasSuffix(entry.Name(), s) {
				suffixed = true
			}
		}
		if !suffixed {
			return nil
		}
		data, err := os.ReadFile(path)
		if err != nil || len(data) > 2<<20 {
			return nil
		}
		rel, _ := filepath.Rel(root, path)
		rel = filepath.ToSlash(rel)
		var best map[string]*parse.Tree
		bestActions := 0
		for _, d := range delims {
			if !strings.Contains(string(data), d[0]) {
				continue
			}
			trees := map[string]*parse.Tree{}
			t := parse.New(entry.Name())
			t.Mode = parse.SkipFuncCheck
			if _, err := t.Parse(string(data), d[0], d[1], trees); err != nil {
				continue
			}
			actions := 0
			for _, tree := range trees {
				actions += countActions(tree.Root)
			}
			if actions > bestActions {
				best, bestActions = trees, actions
			}
		}
		if best != nil {
			found = append(found, &templateFile{rel, string(data), best})
		}
		return nil
	})
	return found
}

func countActions(n parse.Node) int {
	count := 0
	walkTemplate(n, func(parse.Node) { count++ })
	return count
}

func walkTemplate(n parse.Node, visit func(parse.Node)) {
	switch n := n.(type) {
	case *parse.ListNode:
		if n == nil {
			return
		}
		for _, c := range n.Nodes {
			walkTemplate(c, visit)
		}
	case *parse.ActionNode:
		visit(n)
	case *parse.IfNode:
		visit(n)
		walkTemplate(n.List, visit)
		walkTemplate(n.ElseList, visit)
	case *parse.RangeNode:
		visit(n)
		walkTemplate(n.List, visit)
		walkTemplate(n.ElseList, visit)
	case *parse.WithNode:
		visit(n)
		walkTemplate(n.List, visit)
		walkTemplate(n.ElseList, visit)
	case *parse.TemplateNode:
		visit(n)
	}
}

// position is the 1-based line and column of an offset of the file's text
// (0, 0 past its end).
func (f *templateFile) position(pos parse.Pos) (int, int) {
	offset := int(pos)
	if offset > len(f.text) {
		return 0, 0
	}
	before := f.text[:offset]
	return strings.Count(before, "\n") + 1, offset - strings.LastIndex(before, "\n")
}

// templateWalker follows a template's field chains from the data's type.
type templateWalker struct {
	files   []*templateFile
	set     map[string]bool
	file    *templateFile
	data    templateData
	emit    func(fact)
	where   func(token.Pos) (string, int, int)
	named   func(types.Type) *namedType
	seen    map[string]bool
	visited map[string]bool
	// walked holds the files whose templates the walk entered.
	walked map[string]bool
	root   types.Type
	vars   []map[string]types.Type
}

func (w *templateWalker) tree(t *parse.Tree, file *templateFile, dot types.Type, top bool) {
	key := fmt.Sprintf("%s\x00%s\x00%s", file.rel, t.ParseName+"/"+t.Name, types.TypeString(dot, nil))
	if w.visited[key] || len(w.visited) > 200 {
		return
	}
	w.visited[key] = true
	w.walked[file.rel] = true
	saved, savedVars, savedRoot := w.file, w.vars, w.root
	w.file = file
	if top {
		w.root = dot
	}
	w.vars = []map[string]types.Type{{"$": dot}}
	w.list(t.Root, dot)
	w.file, w.vars, w.root = saved, savedVars, savedRoot
}

func (w *templateWalker) list(n *parse.ListNode, dot types.Type) {
	if n == nil {
		return
	}
	for _, c := range n.Nodes {
		w.node(c, dot)
	}
}

func (w *templateWalker) scoped(f func()) {
	w.vars = append(w.vars, map[string]types.Type{})
	f()
	w.vars = w.vars[:len(w.vars)-1]
}

func (w *templateWalker) node(n parse.Node, dot types.Type) {
	switch n := n.(type) {
	case *parse.ActionNode:
		w.pipe(n.Pipe, dot)
	case *parse.IfNode:
		w.scoped(func() {
			w.pipe(n.Pipe, dot)
			w.list(n.List, dot)
		})
		w.list(n.ElseList, dot)
	case *parse.WithNode:
		w.scoped(func() {
			inner := w.pipe(n.Pipe, dot)
			w.list(n.List, inner)
		})
		w.list(n.ElseList, dot)
	case *parse.RangeNode:
		w.scoped(func() {
			over := w.pipeValue(n.Pipe, dot)
			key, elem := rangeTypes(over)
			if len(n.Pipe.Decl) == 1 {
				w.vars[len(w.vars)-1][n.Pipe.Decl[0].Ident[0]] = elem
			} else if len(n.Pipe.Decl) == 2 {
				w.vars[len(w.vars)-1][n.Pipe.Decl[0].Ident[0]] = key
				w.vars[len(w.vars)-1][n.Pipe.Decl[1].Ident[0]] = elem
			}
			w.list(n.List, elem)
		})
		w.list(n.ElseList, dot)
	case *parse.TemplateNode:
		var inner types.Type
		if n.Pipe != nil {
			inner = w.pipe(n.Pipe, dot)
		}
		if inner == nil {
			return
		}
		for _, f := range w.files {
			if w.set != nil && !w.set[f.rel] {
				continue
			}
			if t := f.trees[n.Name]; t != nil {
				w.tree(t, f, inner, false)
			}
		}
	}
}

// pipe reads a pipeline's commands and binds its declared variables; it
// returns the pipeline's type when known.
func (w *templateWalker) pipe(p *parse.PipeNode, dot types.Type) types.Type {
	if p == nil {
		return nil
	}
	result := w.pipeValue(p, dot)
	if len(p.Decl) == 1 && len(w.vars) > 0 {
		w.vars[len(w.vars)-1][p.Decl[0].Ident[0]] = result
	}
	return result
}

func (w *templateWalker) pipeValue(p *parse.PipeNode, dot types.Type) types.Type {
	if p == nil {
		return nil
	}
	var result types.Type
	for i, cmd := range p.Cmds {
		var last types.Type
		for j, arg := range cmd.Args {
			t := w.value(arg, dot)
			if j == 0 {
				last = t
			}
		}
		if len(cmd.Args) == 1 {
			result = last
		} else {
			// A function or method called with arguments: its result
			// type is not followed.
			result = nil
		}
		_ = i
	}
	return result
}

func (w *templateWalker) lookupVar(name string) types.Type {
	for i := len(w.vars) - 1; i >= 0; i-- {
		if t, ok := w.vars[i][name]; ok {
			return t
		}
	}
	return nil
}

// value reads one argument of a command and returns its type when known.
func (w *templateWalker) value(n parse.Node, dot types.Type) types.Type {
	switch n := n.(type) {
	case *parse.DotNode:
		return dot
	case *parse.FieldNode:
		return w.chain(dot, n.Ident, n.Position(), dot == w.root)
	case *parse.VariableNode:
		start := w.lookupVar(n.Ident[0])
		return w.chain(start, n.Ident[1:], n.Position(), n.Ident[0] == "$")
	case *parse.ChainNode:
		start := w.value(n.Node, dot)
		return w.chain(start, n.Field, n.Position(), false)
	case *parse.PipeNode:
		return w.pipeValue(n, dot)
	}
	return nil
}

// chain resolves the fields named from t, reporting each struct field
// read, and returns the type reached (nil when not known). fromRoot says
// t is the data itself, whose map literal keys are known.
func (w *templateWalker) chain(t types.Type, names []string, pos parse.Pos, fromRoot bool) types.Type {
	for i, name := range names {
		if t == nil {
			return nil
		}
		if i == 0 && fromRoot && w.data.entries != nil {
			next, ok := w.data.entries[name]
			if !ok {
				return nil
			}
			t = next
			continue
		}
		base := t
		if p, ok := base.Underlying().(*types.Pointer); ok {
			base = p.Elem()
		}
		if m, ok := base.Underlying().(*types.Map); ok {
			t = m.Elem()
			continue
		}
		obj, _, _ := types.LookupFieldOrMethod(t, true, nil, name)
		switch o := obj.(type) {
		case *types.Var:
			if o.IsField() {
				w.report(o, base, name, pos)
			}
			t = o.Type()
		case *types.Func:
			w.report(o, base, name, pos)
			sig := o.Type().(*types.Signature)
			if sig.Results().Len() == 0 {
				return nil
			}
			t = sig.Results().At(0).Type()
		default:
			return nil
		}
	}
	return t
}

// report emits one read of a field, or call of a method, at the template
// position.
func (w *templateWalker) report(member types.Object, owner types.Type, name string, pos parse.Pos) {
	file, line, column := w.where(member.Pos())
	if file == "" {
		return
	}
	readLine, readColumn := w.file.position(pos)
	if readLine == 0 {
		return
	}
	key := fmt.Sprintf("%s:%d:%d:%s:%d:%d", w.file.rel, readLine, readColumn, file, line, column)
	if w.seen[key] {
		return
	}
	w.seen[key] = true
	w.emit(fact{
		Kind: "template_read", File: w.file.rel, Line: readLine, Column: readColumn,
		Type: w.named(owner), Value: name, Path: fmt.Sprintf("%s:%d:%d", file, line, column),
	})
}

// rangeTypes is the key and element types a range over t gives.
func rangeTypes(t types.Type) (types.Type, types.Type) {
	if t == nil {
		return nil, nil
	}
	if p, ok := t.Underlying().(*types.Pointer); ok {
		if a, ok := p.Elem().Underlying().(*types.Array); ok {
			return types.Typ[types.Int], a.Elem()
		}
	}
	switch u := t.Underlying().(type) {
	case *types.Slice:
		return types.Typ[types.Int], u.Elem()
	case *types.Array:
		return types.Typ[types.Int], u.Elem()
	case *types.Map:
		return u.Key(), u.Elem()
	case *types.Chan:
		return u.Elem(), u.Elem()
	}
	return nil, nil
}

// objectKey names a package-level function, method or variable the same way
// in every package: each package is checked on its own, so the objects an
// importer hands out for another package's names are not the ones that
// package defines.
func objectKey(obj types.Object) string {
	if obj == nil || reflect.ValueOf(obj).IsNil() {
		return ""
	}
	if fn, ok := obj.(*types.Func); ok {
		return fn.FullName()
	}
	if obj.Pkg() == nil {
		return obj.Name()
	}
	return obj.Pkg().Path() + "." + obj.Name()
}
