"""Where a call's value goes and which of the caller's parameters it passes
on (``CallSite.result_use`` and ``CallSite.forwards``), and how replies say
them."""

import unittest

from deepthought.query.result_text import _flow
from deepthought.analysis.tools.tree_sitter.syntax import (
    extract,
    extract_call_sites,
    make_parser,
)


def sites(language, suffix, source):
    content = source.encode()
    tree = make_parser(language, suffix).parse(content)
    definitions = extract(tree, content, "r", "x" + suffix)
    return {
        (s.line, s.callee): (s.result_use, s.forwards)
        for s in extract_call_sites(tree, content, "r", "x" + suffix, definitions)
    }


class GoValueFlowTests(unittest.TestCase):
    def test_result_use_and_forwarded_parameters(self):
        found = sites(
            "go",
            ".go",
            """package p
func (r *R) f(a, b int, c ...string) error {
	x.y = g(a)
	v, err := k(b)
	go w(a)
	defer z()
	func() { inner(a) }()
	s.m[i] = q(v)
	return h(b, c...)
}
func shadow(a int) { if t { a := 1; use(a) } }
""",
        )
        self.assertEqual(found[(3, "g")], ("stored", ("0:a",)))
        self.assertEqual(found[(4, "k")], ("assigned", ("0:b",)))
        self.assertEqual(found[(5, "w")], ("dropped", ("0:a",)))
        self.assertEqual(found[(6, "z")], ("dropped", None))
        # A function literal's call passes on none of the caller's own.
        self.assertEqual(found[(7, "inner")], ("dropped", None))
        self.assertEqual(found[(8, "q")], ("stored", None))
        self.assertEqual(found[(9, "h")], ("returned", ("0:b", "1:c")))
        # A name declared again in the body may not be the parameter.
        self.assertEqual(found[(11, "use")], ("dropped", None))


class ScriptValueFlowTests(unittest.TestCase):
    def test_result_use_and_forwarded_parameters(self):
        found = sites(
            "typescript",
            ".ts",
            """function f(a: number, c = 1, ...d) {
  this.x = g(a);
  const y = m2(a);
  m3(c);
  return await h(c, ...d);
}
const k = (q) => m(q);
""",
        )
        self.assertEqual(found[(2, "g")], ("stored", ("0:a",)))
        self.assertEqual(found[(3, "m2")], ("assigned", ("0:a",)))
        self.assertEqual(found[(4, "m3")], ("dropped", ("0:c",)))
        self.assertEqual(found[(5, "h")], ("returned", ("0:c", "1:d")))
        self.assertEqual(found[(7, "m")], ("returned", ("0:q",)))


class PythonValueFlowTests(unittest.TestCase):
    def test_result_use_and_forwarded_parameters(self):
        found = sites(
            "python",
            ".py",
            """def f(self, a, b: int, c=1, *d, e: int = 2, **kw):
    self.x = g(a)
    y = m(b)
    m2(c)
    lst.append(n(self))
    return h(b, key=e, *d)
""",
        )
        self.assertEqual(found[(2, "g")], ("stored", ("0:a",)))
        self.assertEqual(found[(3, "m")], ("assigned", ("0:b",)))
        self.assertEqual(found[(4, "m2")], ("dropped", ("0:c",)))
        # ``self`` is not a parameter a caller passes.
        self.assertEqual(found[(5, "n")], ("passed", None))
        self.assertEqual(found[(6, "h")], ("returned", ("0:b", "key=e", "1:d")))


class FlowTextTests(unittest.TestCase):
    def test_flow_in_words(self):
        self.assertEqual(
            _flow({"result_use": "returned", "forwards": ["0:a", "key=b"]}),
            "returns its result, passes on its parameters a, b",
        )
        self.assertEqual(_flow({"result_use": "assigned"}), "")
        self.assertEqual(
            _flow({"forwards": ["1:opts"]}), "passes on its parameter opts"
        )


def value_from(language, suffix, source):
    content = source.encode()
    tree = make_parser(language, suffix).parse(content)
    definitions = extract(tree, content, "r", "x" + suffix)
    return {
        (s.line, s.callee): s.value_from
        for s in extract_call_sites(tree, content, "r", "x" + suffix, definitions)
    }


class ValueFromTests(unittest.TestCase):
    """Where each argument's value comes from (``CallSite.value_from``)."""

    def test_go(self):
        found = value_from(
            "go",
            ".go",
            """package p
func (r *R) Report(ctx context.Context, other int) error {
	phase := r.cfg.Phase
	status := compute(phase)
	req := &Req{}
	req.Status = status
	log(other)
	go func() { send(ctx, req) }()
	return r.client.Update(ctx, req)
}
""",
        )
        self.assertEqual(found[(4, "compute")], ("0:3,4",))
        # The parameter's position; a context.Context is no value.
        self.assertEqual(found[(7, "log")], ("0:7,p1",))
        # A value stored into a field of a local reaches it, in closures too.
        self.assertEqual(found[(8, "send")], ("0:8", "1:3,4,5,6,8"))
        self.assertEqual(found[(9, "r.client.Update")], ("0:9", "1:3,4,5,6,9"))

    def test_go_error_result_holds_none_of_the_data(self):
        found = value_from(
            "go",
            ".go",
            """package p
func (a *App) Get(id string) (*Team, error) {
	team, err := a.store.GetByName(id)
	if errors.As(err, &nf) {
		return nil, wrap(err)
	}
	send(team)
	return team, nil
}
""",
        )
        # The error says whether the call failed, not what it read.
        self.assertEqual(found[(4, "errors.As")], ("0:4", "1:4"))
        self.assertEqual(found[(7, "send")], ("0:3,7,p0",))

    def test_go_address_arguments_fill_the_variable(self):
        # A call given a variable's address may fill it in (``Find(&rows)``,
        # ``json.Unmarshal(data, &cfg)``): the variable takes its value.
        found = value_from(
            "go",
            ".go",
            """package p
func (s *S) List(id int) []Row {
	var rows []Row
	s.db.Where(id).Find(&rows)
	send(rows)
	return rows
}
""",
        )
        self.assertEqual(found[(5, "send")], ("0:4,5,p0",))

    def test_go_unnamed_parameters(self):
        found = value_from("go", ".go", "package p\nfunc f(int, string) { g(1) }\n")
        self.assertEqual(found[(2, "g")], ("0:2",))

    def test_typescript(self):
        found = value_from(
            "typescript",
            ".ts",
            """function f(a: number) {
  const s = process.env.X;
  let y = { v: s };
  g(y);
  h(a);
  k(2);
}
""",
        )
        self.assertEqual(found[(4, "g")], ("0:2,3,4",))
        self.assertEqual(found[(5, "h")], ("0:5,p0",))
        self.assertEqual(found[(6, "k")], ("0:6",))

    def test_python(self):
        found = value_from(
            "python",
            ".py",
            """def f(self, a, *, b):
    s = os.environ["X"]
    t = [s]
    g(t, key=a)
    h(b)
    k()
""",
        )
        self.assertEqual(found[(4, "g")], ("0:2,3,4", "*:4,p0"))
        self.assertEqual(found[(5, "h")], ("0:5,p1",))
        self.assertIsNone(found[(6, "k")])

    def test_unpacked_lists_give_each_name_its_element(self):
        # Each name takes only its own element of a list written out on the
        # right, through Promise.all and asyncio.gather too.
        found = value_from(
            "typescript",
            ".ts",
            """async function f() {
  const [me, team] = await Promise.all([
    getMe(),
    getTeam(),
  ]);
  const [, other] = [a(), b()];
  use(team, other);
}
""",
        )
        self.assertEqual(found[(7, "use")], ("0:4,7", "1:6,7"))
        found = value_from(
            "python",
            ".py",
            """async def f():
    me, team = await asyncio.gather(
        get_me(),
        get_team())
    use(team)
""",
        )
        self.assertEqual(found[(5, "use")], ("0:4,5",))
        found = value_from(
            "go",
            ".go",
            """package p
func f() {
	me, team := getMe(),
		getTeam()
	use(team)
}
""",
        )
        self.assertEqual(found[(5, "use")], ("0:4,5",))


if __name__ == "__main__":
    unittest.main()


class ValueFollowingTests(unittest.TestCase):
    """What a local takes its value from beyond plain assignments, and names
    a nested scope declares for itself, in each language."""

    def assertTakes(self, found, key, line, takes=True):
        tokens = {t for entry in found[key] for t in entry.split(":", 1)[1].split(",")}
        (self.assertIn if takes else self.assertNotIn)(str(line), tokens)

    def test_python(self):
        found = value_from(
            "python",
            ".py",
            """def f(self, keys):
    users = load()
    [send(u) for u in users]
    list(map(lambda u: mail(u), users))
    with open_it() as h:
        use(h)
    out = []
    out.append(users[0])
    post(out)
    self.secret = load()
    show(self.name)
    u = other()
    note(u)
    def g(u):
        keep(u)
""",
        )
        # A comprehension's and a lambda's names take what they loop over.
        self.assertTakes(found, (3, "send"), 2)
        self.assertTakes(found, (4, "mail"), 2)
        self.assertTakes(found, (6, "use"), 5)
        # A list a call stores into holds what it is given.
        self.assertTakes(found, (9, "post"), 2)
        # A field is not the whole object: self.name is not self.secret.
        self.assertTakes(found, (11, "show"), 10, takes=False)
        # The comprehension's and the lambda's u are not this u.
        self.assertTakes(found, (13, "note"), 2, takes=False)
        self.assertTakes(found, (13, "note"), 12)
        # Nor is a nested function's parameter.
        self.assertTakes(found, (15, "keep"), 12, takes=False)

    def test_script(self):
        found = value_from(
            "typescript",
            ".ts",
            """async function f({ user }: P, other: Q) {
  send(user);
  const users = await load();
  users.forEach((u) => {
    mail(u);
  });
  load().then((v) => post(v));
  const out = [];
  out.push(users[0]);
  keep(out);
  let e = users;
  try { x(); } catch (e) {
    report(e);
  }
}
""",
        )
        # A destructured parameter is the parameter.
        self.assertTakes(found, (2, "send"), "p0")
        # A callback's parameters take what the call is made on.
        self.assertTakes(found, (5, "mail"), 3)
        self.assertTakes(found, (7, "post"), 7)
        self.assertTakes(found, (10, "keep"), 3)
        # The catch clause's e is its own.
        self.assertTakes(found, (13, "report"), 11, takes=False)

    def test_go(self):
        found = value_from(
            "go",
            ".go",
            """package p
func f(in chan U) {
	ch := make(chan U)
	u := load()
	ch <- u
	v := <-ch
	send(v)
	switch t := u.(type) {
	case T:
		mail(t)
	}
	go func(x U) {
		post(x)
	}(u)
	h := func(u int) {
		keep(u)
	}
	h(1)
	note(Msg{To: 1})
}
""",
        )
        # A channel holds what is sent on it; a type switch's name what it
        # switches on; a literal called where it is written its arguments.
        self.assertTakes(found, (7, "send"), 4)
        self.assertTakes(found, (10, "mail"), 4)
        self.assertTakes(found, (13, "post"), 4)
        # A literal's own parameter is not the outer name.
        self.assertTakes(found, (16, "keep"), 4, takes=False)

    def test_long_chains_and_many_lines_keep_parameters(self):
        source = "def f(a):\n    x0 = a\n" + "".join(
            f"    x{i} = x{i - 1}\n" for i in range(1, 30)
        )
        source += "    send(x29)\n"
        found = value_from("python", ".py", source)
        # Every step of a long chain is followed, and a parameter is kept
        # however many lines reach the argument.
        self.assertTakes(found, (32, "send"), 2)
        self.assertTakes(found, (32, "send"), "p0")


class RunsInTests(unittest.TestCase):
    """``CallSite.runs_in``: the calls a function literal around a call is
    passed to, innermost first."""

    @staticmethod
    def runs(language, suffix, source):
        content = source.encode()
        tree = make_parser(language, suffix).parse(content)
        definitions = extract(tree, content, "r", "x" + suffix)
        return {
            (s.line, s.callee): s.runs_in
            for s in extract_call_sites(tree, content, "r", "x" + suffix, definitions)
        }

    def test_typescript_callbacks_nest(self):
        found = self.runs(
            "typescript",
            ".ts",
            """class Runner {
  async run(job: Job) {
    await this.mutex.using([job.name], 10, async (signal) => {
      await withContext(ctx, async () => {
        await job.run();
      });
    });
    const later = () => job.stop();
    job.done();
  }
}
""",
        )
        # Each holding call by where its CALLS edge is placed: the last name
        # of its callee (`using`), not where `this.mutex.using(` starts.
        self.assertEqual(found[(5, "job.run")], ("4:12", "3:21"))
        self.assertEqual(found[(4, "withContext")], ("3:21",))
        # A literal that is stored, not passed, runs under no call here.
        self.assertIsNone(found[(8, "job.stop")])
        self.assertIsNone(found[(9, "job.done")])
        self.assertIsNone(found[(3, "this.mutex.using")])

    def test_python_and_go_literals(self):
        python = self.runs(
            "python", ".py", "def f(job):\n    lock(lambda: job.run())\n"
        )
        self.assertEqual(python[(2, "job.run")], ("2:4",))
        go = self.runs(
            "go",
            ".go",
            "package p\nfunc f(j Job) {\n\tlock(func() {\n\t\tj.Run()\n\t})\n}\n",
        )
        self.assertEqual(go[(4, "j.Run")], ("3:1",))


class CaughtTests(unittest.TestCase):
    """``CallSite.caught``: whether the caller handles the call's failure."""

    @staticmethod
    def caught(language, suffix, source):
        content = source.encode()
        tree = make_parser(language, suffix).parse(content)
        definitions = extract(tree, content, "r", "x" + suffix)
        return {
            (s.line, s.callee): s.caught
            for s in extract_call_sites(tree, content, "r", "x" + suffix, definitions)
        }

    def test_typescript_try_and_promise_catch(self):
        found = self.caught(
            "typescript",
            ".ts",
            """async function f() {
  try {
    await cache.get(k);
  } catch (e) {
    log(e);
  } finally {
    done();
  }
  try { first(); } finally { second(); }
  load().catch(() => null);
  try {
    run(() => inner());
  } catch {}
  plain();
}
""",
        )
        self.assertEqual(found[(3, "cache.get")], "try")
        # The handler and the finally block are not guarded by the try.
        self.assertIsNone(found[(5, "log")])
        self.assertIsNone(found[(7, "done")])
        # A try without a catch clause handles nothing.
        self.assertIsNone(found[(9, "first")])
        self.assertEqual(found[(10, "load")], "catch")
        self.assertEqual(found[(12, "run")], "try")
        # A function literal's body runs elsewhere, outside the try.
        self.assertIsNone(found[(12, "inner")])
        self.assertIsNone(found[(14, "plain")])

    def test_python_try_except(self):
        found = self.caught(
            "python",
            ".py",
            """def f():
    try:
        cache.get(k)
    except KeyError:
        log()
    try:
        first()
    finally:
        second()
    plain()
""",
        )
        self.assertEqual(found[(3, "cache.get")], "try")
        self.assertIsNone(found[(5, "log")])
        self.assertIsNone(found[(7, "first")])
        self.assertIsNone(found[(10, "plain")])


class CatchHandlingTests(unittest.TestCase):
    """``CallSite.catch_handling``: what the handler does with the failure."""

    @staticmethod
    def handling(language, suffix, source):
        content = source.encode()
        tree = make_parser(language, suffix).parse(content)
        definitions = extract(tree, content, "r", "x" + suffix)
        return {
            s.line: s.catch_handling
            for s in extract_call_sites(tree, content, "r", "x" + suffix, definitions)
            if s.catch_handling
        }

    def test_typescript_handlers(self):
        found = self.handling(
            "typescript",
            ".ts",
            """async function f() {
  try { await a(); } catch (e) { throw new LockError("x"); }
  try { await b(); } catch (e) { throw e; }
  try { await c(); } catch (e) { log.warn("c", e); }
  try { await d(); } catch (e) { return undefined; }
  try { await g(); } catch (e) { return false; }
  try { await h(); } catch (e) { return []; }
  try { await i(); } catch (e) { return defaultProvider; }
  try { await j(); } catch {}
  try { await k(); } catch (e) { metrics.inc(); notifyUser(e); }
  for (const x of xs) {
    try { await l(x); } catch (e) { console.error(e); continue; }
  }
  m().catch(() => null);
  n().catch((e) => console.error(e));
  o().catch(handleError);
  p().catch(() => fallback());
}
""",
        )
        self.assertEqual(
            found,
            {
                2: "rethrows as LockError",
                3: "rethrows",
                4: "calls log.warn and carries on",
                5: "returns nothing (silent)",
                6: "returns false (silent)",
                7: "returns [] (silent)",
                8: "falls back to defaultProvider",
                9: "ignores it (silent)",
                10: "calls metrics.inc and carries on",
                12: "skips this iteration (silent)",
                14: "returns nothing (silent)",
                15: "calls console.error and carries on",
                16: "passes to handleError",
                17: "calls fallback and carries on",
            },
        )

    def test_python_handlers(self):
        found = self.handling(
            "python",
            ".py",
            """def f():
    try:
        a()
    except KeyError as e:
        raise LookupFailed(str(e)) from e
    try:
        b()
    except Exception:
        logger.exception("b")
    try:
        c()
    except Exception:
        return None
    try:
        d()
    except Exception:
        pass
""",
        )
        self.assertEqual(
            found,
            {
                3: "rethrows as LookupFailed",
                7: "calls logger.exception and carries on",
                11: "returns nothing (silent)",
                15: "ignores it (silent)",
            },
        )

    def test_go_error_checks(self):
        found = self.handling(
            "go",
            ".go",
            """package x; import "google.golang.org/grpc/status"

func f() (int, error) {
	v, err := a.Get(ctx)
	if err != nil {
		return 0, fmt.Errorf("get: %w", err)
	}
	if err := b.Do(); err != nil {
		log.Error(err)
		return 0, nil
	}
	x, err := e.Load()
	if err != nil {
		return 0, status.Error(codes.Internal, "x")
	}
	z, err := m.Get()
	if err != nil {
		return defaultCount, nil
	}
	if _, err := k.Ping(); err != nil {
		log.Fatal(err)
	}
	for _, s := range xs {
		if err := s.Run(); err != nil {
			continue
		}
	}
	w, err := q.Read()
	if err != nil {
		log.Printf("read: %v", err)
	}
	return d.X()
}
""",
        )
        self.assertEqual(
            found,
            {
                4: "returns the error",
                8: "returns 0 (silent)",
                12: "returns the error as status.Error",
                16: "falls back to defaultCount",
                20: "panics",
                24: "skips this iteration (silent)",
                28: "calls log.Printf and carries on",
            },
        )

    def test_go_error_result_decides_returned_errors(self):
        # Whether a return hands its caller an error is read from the
        # function's declared ``error`` result, never from the callee's name.
        found = self.handling(
            "go",
            ".go",
            """package x

import (
	"errors"
	pkgerrors "github.com/pkg/errors"
)

func f() (int, error) {
	v, err := a.Get(ctx)
	if err != nil {
		return 0, ErrNotFound
	}
	w, err := b.Get(ctx)
	if err != nil {
		return 0, pkgerrors.New("b")
	}
	u, err := e.Get(ctx)
	if err != nil {
		return 0, respond(ctx, 404)
	}
	return v + w + u, nil
}

func g() error {
	if err := c.Do(); err != nil {
		return errors.New("c failed")
	}
	return nil
}

func h() (int, string) {
	z, err := d.Get()
	if err != nil {
		return 0, errors.New("not an error result")
	}
	return z, ""
}
""",
        )
        self.assertEqual(
            found,
            {
                9: "returns the error as ErrNotFound",
                13: "returns the error as pkgerrors.New",
                17: "returns 0 (silent)",
                25: "returns the error as errors.New",
                32: "returns 0 (silent)",
            },
        )
