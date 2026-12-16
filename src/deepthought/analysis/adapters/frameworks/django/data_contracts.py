"""Django's column names for model fields, from Django's own code.

``native/names.py`` builds each field with Django's own field class and
asks it ``get_attname_column()``: ``db_column`` when given, else the field's
attname (``author_id`` for a ``ForeignKey`` named ``author``). Django is the
release the project declares (``python_dependencies.declared``: a lockfile
pin, else a requirement's specifier, resolved by pip), installed from its
wheel (and its own dependencies, asgiref and sqlparse) with ``pip install
--only-binary :all: --target`` into the cache. Only Django runs; nothing
of the analyzed project is imported.

A project that declares no Django, or whose Django cannot be installed,
gets no names, and the reason is returned for a warning.

``library_models`` tells which classes of installed packages are Django
models, for a project model whose base comes from one: the SCIP index
names the distribution and release of the base, that release is installed
from its own wheel without its dependencies, and its source is parsed (never
imported) to follow the base's own bases to django.db.models.Model, through
its modules and the project's Django.
"""

from hashlib import sha256
from importlib import resources
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

from deepthought.common.cache import cache_directory
from deepthought.analysis.adapters.languages.python.dependencies import declared

_TIMEOUT = 300
_DJANGO = re.compile(r"^django(\[[^\]]*\])?\s*([<>=!~;].*)?$", re.I)


def project_requirement(root):
    """The requirement string for Django the workspace declares (a pin
    first), or None."""
    found = []
    for requirement in declared(root):
        match = _DJANGO.match(requirement.strip())
        if match:
            specifier = (match.group(2) or "").split(";")[0].strip()
            found.append(f"Django{specifier}")
    pinned = sorted(r for r in found if "==" in r)
    if pinned:
        return pinned[-1]
    return sorted(found)[-1] if found else None


def install(requirement, environ):
    """The directory Django ``requirement`` is installed in, installing it
    into the cache when missing."""
    key = sha256(requirement.encode()).hexdigest()[:16]
    target = cache_directory(environ) / "django" / key
    if (target / "django" / "__init__.py").is_file():
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    scratch = tempfile.mkdtemp(dir=target.parent, prefix=".install-")
    try:
        completed = subprocess.run(
            [
                sys.executable,
                "-m",
                "pip",
                "--disable-pip-version-check",
                "--no-input",
                "install",
                "--only-binary",
                ":all:",
                "--target",
                scratch,
                requirement,
            ],
            capture_output=True,
            text=True,
            timeout=_TIMEOUT,
            env={**environ, "PYTHONNOUSERSITE": "1"},
        )
        if completed.returncode != 0:
            raise RuntimeError(
                f"pip install {requirement} failed: {completed.stderr.strip()[-300:]}"
            )
        try:
            os.replace(scratch, target)
        except OSError:
            if not (target / "django" / "__init__.py").is_file():
                raise
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    return target


def _key(request):
    return json.dumps(list(request), separators=(",", ":"))


def column_names(root, requests, environ=None):
    """(names, reason): ``names`` maps each request (field class name, field
    name, db_column or None) to Django's column name; ``reason`` is None, or
    why no name could be read."""
    environ = dict(os.environ if environ is None else environ)
    requests = sorted(set(requests), key=_key)
    if not requests:
        return {}, None
    requirement = project_requirement(root)
    if requirement is None:
        return {}, "no Django declared in a requirements file, pyproject or lockfile"
    try:
        target = install(requirement, environ)
    except (RuntimeError, OSError, subprocess.SubprocessError) as error:
        return {}, str(error)
    script = resources.files(__package__).joinpath("native/names.py")
    with resources.as_file(script) as path:
        try:
            completed = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-c",
                    "import sys, runpy; sys.path.insert(0, sys.argv[1]); "
                    "runpy.run_path(sys.argv[2], run_name='__main__')",
                    str(target),
                    str(path),
                ],
                input=json.dumps([list(r) for r in requests]),
                capture_output=True,
                text=True,
                timeout=_TIMEOUT,
                env={k: v for k, v in environ.items() if k != "DJANGO_SETTINGS_MODULE"},
            )
        except subprocess.SubprocessError as error:
            return {}, str(error)
    if completed.returncode != 0:
        return {}, f"Django's naming failed: {completed.stderr.strip()[-300:]}"
    found = json.loads(completed.stdout or "{}")
    return {r: found[_key(r)] for r in requests if _key(r) in found}, None


# A class an installed Python distribution declares, as scip-python names
# it: ``scip-python python <distribution> <release> `<module>`/<Class>#``.
_LIBRARY_CLASS = re.compile(r"scip-python python (\S+) (\S+) `([^`]+)`/(\w+)#")
# Where Django declares the model base.
_MODEL_MODULES = ("django.db.models", "django.db.models.base")


def library_class(symbols):
    """(distribution, release, module, class) of the first symbol naming a
    class of an installed distribution, else None."""
    for symbol in symbols or ():
        match = _LIBRARY_CLASS.fullmatch(symbol)
        if match:
            return match.groups()
    return None


def _install_release(requirement, environ):
    """The directory one release (``name==version``) is installed in, from
    its own wheel only, without its dependencies (its source is read, never
    run); installed into the cache when missing."""
    key = sha256(requirement.encode()).hexdigest()[:16]
    target = cache_directory(environ) / "django" / "releases" / key
    if (target / ".installed").is_file():
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    scratch = tempfile.mkdtemp(dir=target.parent, prefix=".install-")
    try:
        completed = subprocess.run(
            [
                sys.executable,
                "-m",
                "pip",
                "--disable-pip-version-check",
                "--no-input",
                "install",
                "--no-deps",
                "--only-binary",
                ":all:",
                "--target",
                scratch,
                requirement,
            ],
            capture_output=True,
            text=True,
            timeout=_TIMEOUT,
            env={**environ, "PYTHONNOUSERSITE": "1"},
        )
        if completed.returncode != 0:
            raise RuntimeError(
                f"pip install {requirement} failed: {completed.stderr.strip()[-300:]}"
            )
        (Path(scratch) / ".installed").write_text(requirement)
        try:
            os.replace(scratch, target)
        except OSError:
            if not (target / ".installed").is_file():
                raise
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    return target


def _module_file(roots, module):
    for root in roots:
        base = Path(root, *module.split("."))
        for path in (base.with_suffix(".py"), base / "__init__.py"):
            if path.is_file():
                return path
    return None


def _module_names(path, module):
    """({name: (module, name or None)} the module's imports bind, {class
    name: [written bases]}) of one source file, parsed, never run."""
    import ast

    try:
        tree = ast.parse(path.read_bytes())
    except (SyntaxError, ValueError, OSError):
        return {}, {}
    package = module if path.name == "__init__.py" else module.rpartition(".")[0]
    imports, classes = {}, {}
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    imports[alias.asname] = (alias.name, None)
                else:
                    head = alias.name.partition(".")[0]
                    imports[head] = (head, None)
        elif isinstance(node, ast.ImportFrom):
            source = node.module or ""
            if node.level:
                parts = package.split(".")
                parts = parts[: len(parts) - node.level + 1]
                source = ".".join([*parts, *([source] if source else [])])
            for alias in node.names:
                imports[alias.asname or alias.name] = (source, alias.name)
        elif isinstance(node, ast.ClassDef):
            classes[node.name] = [ast.unparse(b) for b in node.bases]
    return imports, classes


def _is_model(roots, module, name, seen):
    """Whether class ``name`` of ``module``, read in the sources under
    ``roots``, has django.db.models.Model among its bases, through any
    number of classes those sources declare."""
    if module in _MODEL_MODULES and name == "Model":
        return True
    if (module, name) in seen or len(seen) > 50:
        return False
    seen = seen | {(module, name)}
    path = _module_file(roots, module)
    if path is None:
        return False
    imports, classes = _module_names(path, module)
    if name not in classes:
        # A name the module imports and hands on (a re-export).
        source = imports.get(name)
        return bool(source and source[1]) and _is_model(
            roots, source[0], source[1], seen
        )
    for written in classes[name]:
        head, _, rest = written.partition(".")
        if not rest and head in classes:
            if _is_model(roots, module, head, seen):
                return True
            continue
        source = imports.get(head)
        if source is None:
            continue
        origin, imported = source
        if rest:
            # ``models.Model``: an attribute of an imported module.
            target = origin if imported is None else f"{origin}.{imported}"
            parent, _, last = f"{target}.{rest}".rpartition(".")
        else:
            parent, last = origin, imported
        if last and _is_model(roots, parent, last, seen):
            return True
    return False


def library_models(root, classes, environ=None):
    """(models, unread): the classes (distribution, release, module, class)
    that are Django models, read in the source of the release the index
    names (and, through it, the project's Django), and {release: reason}
    for each release that could not be installed."""
    environ = dict(os.environ if environ is None else environ)
    roots, unread, found = {}, {}, set()
    django = None
    for distribution, release, module, name in sorted(set(classes)):
        if _module_file([root], module) is not None:
            continue  # the project's own module, as its index names it
        requirement = f"{distribution}=={release}"
        if requirement not in roots and requirement not in unread:
            try:
                roots[requirement] = _install_release(requirement, environ)
            except (RuntimeError, OSError, subprocess.SubprocessError) as error:
                unread[requirement] = str(error)
        if requirement not in roots:
            continue
        searched = [roots[requirement]]
        if not module.startswith("django."):
            if django is None:
                django = False
                declared_django = project_requirement(root)
                if declared_django is not None:
                    try:
                        django = install(declared_django, environ)
                    except (RuntimeError, OSError, subprocess.SubprocessError):
                        django = False
            if django:
                searched.append(django)
        if _is_model(searched, module, name, frozenset()):
            found.add((distribution, release, module, name))
    return found, unread
