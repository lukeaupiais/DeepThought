from pathlib import Path

from deepthought.analysis.adapters.languages.go import generated as go_generated
from deepthought.analysis.adapters.languages.go.generated import Plugin


REQUIRES = {
    "google.golang.org/protobuf": "v1.32.0",
    "google.golang.org/grpc": "v1.60.1",
    "github.com/grpc-ecosystem/grpc-gateway/v2": "v2.18.0",
}


def test_buf_v1_remote_plugins_keep_their_options_and_pinned_versions():
    text = """
version: v1
plugins:
  - plugin: buf.build/protocolbuffers/go:v1.31.0
    out: ./
    opt: paths=source_relative
  - plugin: buf.build/grpc/go
    out: ./
    opt:
      - paths=source_relative
      - require_unimplemented_servers=false
  - plugin: buf.build/grpc/python:v1.57.0
    out: ./python
"""
    plugins, skipped = go_generated.configured_plugins(text, REQUIRES)
    assert plugins == [
        Plugin("protoc-gen-go", "v1.31.0"),
        # grpc 1.60 is older than what protoc-gen-go-grpc 1.5 generates for.
        Plugin(
            "protoc-gen-go-grpc", "v1.3.0", ("require_unimplemented_servers=false",)
        ),
    ]
    assert skipped == {}


def test_buf_v2_local_plugins_run_from_published_modules_or_names():
    text = """
version: v2
plugins:
  - local: ["go", "run", "example.com/gen/cmd/protoc-gen-go-thing/v3@v3.0.0-20260101000000-abcdef123456"]
    out: api
    opt: paths=source_relative
  - local: protoc-gen-go
    out: api
  - local: ["go", "run", "./cmd/protoc-gen-own"]
    out: api
"""
    plugins, skipped = go_generated.configured_plugins(text, REQUIRES)
    assert plugins == [
        Plugin(
            "protoc-gen-go-thing",
            "v3.0.0-20260101000000-abcdef123456",
            (),
            "example.com/gen/cmd/protoc-gen-go-thing/v3",
        ),
        Plugin("protoc-gen-go", "v1.32.0"),
    ]
    # The repository's own plugin is never run.
    assert list(skipped) == ["['go', 'run', './cmd/protoc-gen-own']"]


def test_without_configuration_the_required_runtimes_name_the_generators():
    assert go_generated.default_plugins(REQUIRES, services=True) == [
        Plugin("protoc-gen-go", "v1.32.0"),
        Plugin("protoc-gen-go-grpc", "v1.3.0"),
        Plugin("protoc-gen-grpc-gateway", "v2.18.0"),
    ]
    assert go_generated.default_plugins(REQUIRES, services=False) == [
        Plugin("protoc-gen-go", "v1.32.0"),
    ]
    newer = {**REQUIRES, "google.golang.org/grpc": "v1.70.0"}
    assert Plugin("protoc-gen-go-grpc", "v1.5.1") in go_generated.default_plugins(
        newer, services=True
    )


def test_candidates_are_protos_whose_go_code_is_missing(tmp_path: Path):
    (tmp_path / "api" / "v1").mkdir(parents=True)
    (tmp_path / "old").mkdir()
    (tmp_path / "done").mkdir()
    (tmp_path / "done" / "done.pb.go").write_text("package done\n")
    (tmp_path / "other").mkdir()
    (tmp_path / "other" / "main.go").write_text("// x\npackage main\n")
    texts = {
        # The import path maps to a directory of the module.
        "proto/api.proto": 'option go_package = "example.com/m/v2/api/v1;v1";\n',
        # Written before the module's major version: beside the .proto.
        "old/old.proto": 'option go_package = "example.com/m/old";\n',
        "done/done.proto": 'option go_package = "example.com/m/v2/done";\n',
        # Another module's code is not this repository's to generate.
        "ext/ext.proto": 'option go_package = "other.org/x";\n',
        "plain/plain.proto": 'syntax = "proto3";\n',
        # Another package already lives where the code would go.
        "other/o.proto": 'option go_package = "example.com/m/v2/other;other";\n',
    }
    modules = {"example.com/m/v2": ""}
    found = go_generated.candidates(tmp_path, sorted(texts), texts, modules)
    assert found == {
        "proto/api.proto": ("", "api/v1"),
        "old/old.proto": ("", "old"),
        "ext/ext.proto": ("", "ext"),
    }


def test_candidates_outside_any_module_are_left_out(tmp_path: Path):
    texts = {"tools/x.proto": 'option go_package = "example.com/tools";\n'}
    modules = {"example.com/svc": "svc"}
    assert go_generated.candidates(tmp_path, list(texts), texts, modules) == {}
