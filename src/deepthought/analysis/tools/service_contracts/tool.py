"""ServiceContractTool: HTTP routes servers declare and the requests clients make.

Routes and requests are read from Java/Spring, Python, JavaScript/TypeScript
and Go sources (see ``deepthought.analysis.tools.service_contracts``). Each route is an
HttpRoute node linked from its handler by HANDLES (from its file when the
handler is not a declaration); each request that one rule ties to exactly one
route links its calling declaration to it by REQUESTS. The handlers and
callers are the tree-sitter declarations of the same files, with the same
identities, so a revision that also contains tree-sitter output joins them.
"""

from collections import Counter, defaultdict
from hashlib import sha256
import contextlib
import dataclasses
from pathlib import Path, PurePosixPath
import functools
import json
import os
import posixpath
import importlib.util
import itertools
import re
import subprocess
import time

from deepthought._version import __version__
from deepthought.common.background import Background
from ..data_contracts.tables import (
    GO_SQL_PACKAGES,
    PYTHON_SQL_MODULES,
    SCRIPT_SQL_MODULES,
    resolve_script_module,
)
from deepthought.analysis.adapters.languages.typescript import modules as ts_modules
from deepthought.analysis.engine.reuse.file_facts import keep_file_facts
from deepthought.analysis.tools.tree_sitter.tree_memo import (
    forget as forget_tree_answers,
)
from deepthought.analysis.engine import grammar_gaps
from deepthought.analysis.engine.orchestrator import (
    analyze_repository,
    source_languages,
)
from deepthought.analysis.adapters.languages.go import (
    callgraph as go_callgraph,
    facts as go_facts,
)
from deepthought.analysis.adapters.languages.typescript import (
    callgraph as js_callgraph,
    dependencies as js_dependencies,
    facts as ts_facts,
)
from .contributions import (
    file_route_readers,
    client_generators,
    go_handler_bodies,
    go_routers,
    script_client_methods,
    client_methods,
    message_readers,
    indexed_route_readers,
    project_route_readers,
    field_types,
    route_payloads as route_payload_readers,
    script_reply_objects,
    script_request_bodies,
    url_builders,
    wire_names,
)
from .rpc import grpc as grpc_contracts
from .rpc import jsonrpc as jsonrpc_contracts
from .rpc.generated_fields import (
    GENERATED_FIELD_RULE as PROTO_FIELD_MEMBER_RULE,
    generated_members as _generated_members,
)
from .routes import openapi_specs
from . import resolve as contract_rules
from .environment.config_documents import (
    ConfigDocuments,
    ConstantItems,
    FileConfig,
    GoValueReads,
    NodeConfig,
    PythonConfigReads,
    ScriptSettings,
)
from deepthought.analysis.adapters.frameworks.spring_cloud_stream.bindings import (
    MavenModules,
    extract_stream,
)
from deepthought.analysis.adapters.frameworks.fastify.plugins import FastifyPlugins
from .routes.script_proxies import ProxyRoutes
from .routes.script_replies import (
    declared_function,
    reply_payloads,
    request_payloads,
)
from .routes.static_folders import origins as static_origins
from .routes.static_folders import static_folders
from deepthought.analysis.adapters.frameworks.ts_rest.contracts import TsRest
from .environment.deployed import Deployments, command_line, deployed_units, locust_host
from .values.folding import (
    Folder,
    compiler_values,
    config_values,
    environment_memory,
    environment_readers,
    environment_sources,
    environment_values,
    module_constants,
    remember_environment,
    ROUTE_NAME,
    url_builders as folded_url_builders,
)
from .values.python_constants import ModuleConstants
from .values.script_returns import ScriptReturns
from .payloads.go_payloads import MapShape, client_replies, handler_payloads
from .environment import environment_reads
from . import listings as literal_listings
from . import suspects as suspect_sites
from .environment.dotenv_files import dotenv_units, with_dotenv

from ..components.tool import config_key_name, environment_name
from .values import go_modules
from .routes import go_routes as go_routes_module
from deepthought.analysis.adapters.frameworks.aws_cdk import constructs as aws_cdk
from deepthought.analysis.adapters.frameworks.aws_sdk import messaging as aws_messaging
from .environment import datastores
from . import error_codes
from .brokers import (
    mqtt_topics,
    pg_notify,
    redis_lists,
    redis_pubsub,
    python_signals,
    python_sockets,
)
from .jobs import python_jobs, script_jobs, script_queues
from deepthought.analysis.adapters.frameworks.redux import slices as store_slices
from deepthought.analysis.adapters.frameworks.redux import actions as store_actions
from deepthought.analysis.adapters.frameworks.temporal import queues as temporal_queues
from .brokers.redis_pubsub import REDIS_PACKAGES
from .brokers import nats as nats_subjects
from .payloads import python_payloads
from .payloads import wire_fields
from ..scip.calls import ScipReferences
from ..scip.indexers import stand_in_configs
from .routes.gateways import (
    caddy_routes,
    nginx_routes,
    ocelot_routes,
    spring_gateway_routes,
    yarp_routes,
)
from .rpc.graphql import (
    CLIENTS as GRAPHQL_CLIENTS,
    SERVERS as GRAPHQL_SERVERS,
    GraphqlDeclaration,
    RESOLVER_MAP_SERVERS,
    client_operations,
    extract_nest_resolvers,
    extract_resolver_maps,
    follow_reference,
    operation_fields,
    schema_fields,
    template_schemas,
)
from .routes.http import ANY_METHOD, PLACEHOLDER
from .model import HttpRequest, HttpRoute, Unread
from .environment import listeners
from .rpc.protoc import python_descriptors, route_path
from .brokers.messaging import (
    JS_CLIENT_PATTERNS,
    MessageEndpoint,
    MessageUnread,
    PayloadKeys,
    extract_messaging,
    go_broker_file,
    stomp_prefixes,
)
from .routes.openapi import generated_apis
from .routes.csharp_http import (
    extract_csharp_requests,
    extract_refit_requests,
    global_usings,
    typed_client_bases,
    typed_client_registrations,
)
from deepthought.analysis.adapters.frameworks.laravel.routes import (
    extract_laravel,
    route_loaders,
)
from deepthought.analysis.adapters.frameworks.trpc import procedures as trpc_contracts
from .routes.php import extract_php, php_wrapper_facts, symfony_argument_name
from deepthought.analysis.adapters.frameworks.spring.web import (
    SpringConfig,
    _module_root,
    extract_spring,
    java_constants,
    java_constructions,
)
from .values.indexed_calls import IndexedCalls
from .rpc.python_graphql import PythonGraphql
from .values.script_constants import ScriptCalls, ScriptConstants, angular_defines
from .installed import InstalledPackages
from .routes.web import (
    ROUTE_OBJECT,
    compose_express_prefixes,
    script_reexports,
    compose_python_prefixes,
    axios_exports,
    axios_imports,
    express_routers,
    extract_web,
    nest_settings,
    python_module_listers,
    python_routers,
    typed_python_routers,
    python_router_parameters,
)
from ..tree_sitter.syntax import identifier, make_parser, script_source
from deepthought.core.tools.base import AnalysisTool, ToolCapability, ToolMetadata
from deepthought.core.tools.contracts import (
    NodeData,
    RelationshipData,
    StandardizedOutput,
    ToolExecutionMetadata,
)
from deepthought.core.tools.evidence import EvidenceRule, register_rule
from deepthought.core.tools.registry import register_tool

SUPPORTED_LANGUAGES = (
    "csharp",
    "go",
    "java",
    "javascript",
    "php",
    "python",
    "typescript",
)

_LARAVEL_RULE = register_rule(
    EvidenceRule(
        "service-contracts.laravel-route",
        "pattern_matched",
        "A call on Laravel's Route facade (or, in a Lumen project, on "
        "$router) declares this route: get, post, put, patch, delete, "
        "options, any, match, view or redirect with a literal path, or the "
        "actions of resource/apiResource (only/except applied), under the "
        "literal prefixes of the enclosing groups and of the code that loads "
        "the route file (a RouteServiceProvider group, withRouting's api "
        "prefix, a Lumen router group). The handler is the controller method "
        "the action names, resolved through the file's imports or a unique "
        "class name.",
    )
)

PAYLOAD_RULES = {
    "request": register_rule(
        EvidenceRule(
            "service-contracts.nestjs-body-type",
            "resolved",
            "A NestJS route handler's parameter decorated @Body() of "
            "@nestjs/common is written with this type: the TypeScript "
            "compiler resolves the type's name (through imports, re-exports "
            "and path aliases) to this declaration of the repository; "
            "Promise<T>, Observable<T>, arrays, unions and Partial<T> carry "
            "the types inside them.",
        )
    ),
    "response": register_rule(
        EvidenceRule(
            "service-contracts.nestjs-response-type",
            "resolved",
            "A NestJS route handler's written return type names this type: "
            "the TypeScript compiler resolves the name to this declaration "
            "of the repository; Promise<T>, Observable<T>, arrays, unions "
            "and Partial<T> carry the types inside them. An inferred return "
            "type is not read.",
        )
    ),
}

# What a JavaScript or TypeScript handler reads from the request object
# and sends through the reply object its router library gives it
# (routes.script_replies).
SCRIPT_REPLY_RULES = {
    "request": register_rule(
        EvidenceRule(
            "service-contracts.script-request-received",
            "resolved",
            "An inline route handler reads this expression as its request "
            "body from the request object its router library gives it (the "
            "library's plugin names the parameter and the members that "
            "hold the body, such as Express's req.body, koa's "
            "ctx.request.body and Hono's c.req.valid('json')), and the "
            "TypeScript compiler resolves its type, or the type it is cast "
            "or declared as, to this declaration of the repository.",
        )
    ),
    "response": register_rule(
        EvidenceRule(
            "service-contracts.script-reply-sent",
            "resolved",
            "An inline route handler sends this value as its reply body "
            "through the reply object its router library gives it (the "
            "library's plugin names the parameter and the methods or "
            "property that send the body, such as Express's res.json, "
            "Hono's c.json and koa's ctx.body), and the TypeScript compiler "
            "resolves the value's type to this declaration of the "
            "repository: a written type, an inferred type, or the types "
            "an object literal's values carry.",
        )
    ),
}

# An object literal sent or read where no written type names it.
INLINE_TYPE_RULE = register_rule(
    EvidenceRule(
        "service-contracts.inline-type",
        "resolved",
        "The value this contract carries is written as an object literal "
        "that no written type names (in place, held by a variable declared "
        "without a type, or returned by a function of the repository "
        "declared without a return type): the TypeScript compiler reads the "
        "literal, and its keys are the fields the document holds at this "
        "place. What each key's value carries is carried under the key.",
    )
)

MESSAGE_PAYLOAD_RULES = {
    "request": register_rule(
        EvidenceRule(
            "service-contracts.nestjs-message-payload-type",
            "resolved",
            "A NestJS @MessagePattern or @EventPattern handler's parameter "
            "decorated @Payload() (else its first parameter, when that has "
            "no decorator) is written with this type: the TypeScript "
            "compiler resolves the type's name to this declaration of the "
            "repository; Promise<T>, Observable<T>, arrays, unions and "
            "Partial<T> carry the types inside them.",
        )
    ),
    "response": register_rule(
        EvidenceRule(
            "service-contracts.nestjs-message-reply-type",
            "resolved",
            "A NestJS @MessagePattern handler's written return type names "
            "this type: the TypeScript compiler resolves the name to this "
            "declaration of the repository; Promise<T>, Observable<T>, "
            "arrays, unions and Partial<T> carry the types inside them.",
        )
    ),
}
# What a producer sends, by client: the TypeScript compiler's types of the
# value at the span the site's reader records.
SENT_PAYLOAD_RULES = {
    "nestjs-microservices": {
        "request": register_rule(
            EvidenceRule(
                "service-contracts.nestjs-client-data-type",
                "resolved",
                "A NestJS ClientProxy's send(pattern, data) or emit(pattern, "
                "data) sends a value of this type: the TypeScript compiler "
                "gives the type written where the value's name is declared, "
                "else its type (an instance, an inferred value), and the "
                "types of an object or array literal's members.",
            )
        )
    },
    "kafkajs": {
        "request": register_rule(
            EvidenceRule(
                "service-contracts.kafkajs-message-value-type",
                "resolved",
                "A kafkajs producer's send() writes a message whose value is "
                "JSON.stringify(x) (directly or inside Buffer.from) of a "
                "value of this type, as the TypeScript compiler gives it.",
            )
        )
    },
}

_GO_KAFKA_VALUE_RULE = register_rule(
    EvidenceRule(
        "service-contracts.go-kafka-message-value-type",
        "resolved",
        "A Go Kafka message (a kafka-go Message, a sarama ProducerMessage or "
        "a confluent-kafka-go Message) whose Value is the result of "
        "encoding/json's Marshal of a value of this type, held in a variable "
        "assigned once and read through conversions; the Go type checker "
        "gives the type and its declaration.",
    )
)
SENT_PAYLOAD_RULES.update(
    {
        client: {"request": _GO_KAFKA_VALUE_RULE}
        for client in ("kafka-go", "sarama", "confluent-kafka-go")
    }
)

GO_PAYLOAD_RULES = {
    "request": register_rule(
        EvidenceRule(
            "service-contracts.go-request-body-type",
            "resolved",
            "A Go route handler decodes its request body into a value of this "
            "type: gin's Context.Bind/ShouldBind/BindJSON/ShouldBindJSON, "
            "echo's Context.Bind, fiber's Ctx.BodyParser or (v3) "
            "Ctx.Bind().Body, JSON, XML, Form, MultipartForm, MsgPack or CBOR, "
            "or encoding/json's "
            "Decoder.Decode on json.NewDecoder(r.Body) of the handler's "
            "*http.Request; the Go type checker gives the argument's named "
            "type (through pointers and slices) and its declaration.",
        )
    ),
    "response": register_rule(
        EvidenceRule(
            "service-contracts.go-response-body-type",
            "resolved",
            "A Go route handler encodes its response from a value of this "
            "type: gin's Context.JSON (IndentedJSON, PureJSON, SecureJSON, "
            "AsciiJSON), echo's Context.JSON/JSONPretty, fiber's Ctx.JSON, or "
            "encoding/json's Encoder.Encode on json.NewEncoder(w) of the "
            "handler's http.ResponseWriter; the Go type checker gives the "
            "argument's named type (through pointers and slices) and its "
            "declaration.",
        )
    ),
}

# The same types, read in a function of the module the handler passes its
# request context to.
GO_HELPER_PAYLOAD_RULES = {
    "request": register_rule(
        EvidenceRule(
            "service-contracts.go-request-body-type-in-helper",
            "resolved",
            "A Go route handler passes its request context (gin's *Context, "
            "echo's Context, fiber's *Ctx or Ctx, net/http's *Request) to a "
            "function of the module that decodes the request body into a "
            "value of this type, as service-contracts.go-request-body-type "
            "reads it; the Go type checker gives the call, the callee and "
            "the parameter receiving the context, followed up to four calls "
            "deep (via lists the functions). A value the helper takes as an "
            "interface parameter (v any) has the static type of the argument "
            "the call gives it.",
        )
    ),
    "response": register_rule(
        EvidenceRule(
            "service-contracts.go-response-body-type-in-helper",
            "resolved",
            "A Go route handler passes its request context (or net/http's "
            "ResponseWriter) to a function of the module that encodes the "
            "response from a value of this type, as "
            "service-contracts.go-response-body-type reads it; the Go type "
            "checker gives the call, the callee and the parameter receiving "
            "the context, followed up to four calls deep (via lists the "
            "functions). A value the helper takes as an interface parameter "
            "(v any) has the static type of the argument the call gives it.",
        )
    ),
}

# What a client takes the reply of a route it requests as: CARRIES edges
# from the route marked ``side: client``, beside the types its handler
# writes, so the reply's fields reach both sides' types.
# How many generic classes or helpers a reply type is followed through.
_TYPE_PARAMETER_DEPTH = 8

CLIENT_REPLY_RULES = {
    "script-type-argument": register_rule(
        EvidenceRule(
            "service-contracts.client-reply-type-argument",
            "resolved",
            "A JavaScript or TypeScript request linked to the route is a call "
            "written with type arguments (an HTTP client's get<T>(url)), or "
            "its URL is an argument of its own of such a call (a generated "
            'client\'s fetchJson<{status: 200; data: T}>("/items", init)); '
            "the TypeScript compiler resolves the names in the first one "
            "to these "
            "declarations of the repository (Promise<T>, arrays and unions "
            "carry the types inside them).",
        )
    ),
    "script-return": register_rule(
        EvidenceRule(
            "service-contracts.client-reply-return-type",
            "pattern_matched",
            "The innermost function holding a JavaScript or TypeScript "
            "request linked to the route has a written return type, else "
            "return statements cast with as or satisfies, naming this type; "
            "the TypeScript compiler resolves the name. That the function "
            "returns the reply (not something built from it) is assumed; a "
            "type argument of a generic of the repository that holds it in "
            "no field of its own (a handle whose methods yield it) is the "
            "reply too. A function that returns the request's description "
            "(an object holding its URL) does not take the reply: the "
            "functions calling it, as the index resolves the calls, do.",
        )
    ),
    "python-return": register_rule(
        EvidenceRule(
            "service-contracts.client-reply-python-return",
            "pattern_matched",
            "The innermost Python function holding a request linked to the "
            "route has a return annotation naming this class (list[T], "
            "Optional[T] carry T), else its own return statements construct "
            "it; a scip-python index resolves each name. That the function "
            "returns the reply is assumed.",
        )
    ),
    "go-decode": register_rule(
        EvidenceRule(
            "service-contracts.client-reply-go-decode",
            "pattern_matched",
            "The innermost Go function holding a request linked to the route "
            "decodes into a value of this type with encoding/json "
            "(Decoder.Decode on json.NewDecoder(x.Body) of a value that is "
            "not its own *http.Request parameter, or Unmarshal); the Go "
            "type checker gives the named type (through pointers and "
            "slices) and its declaration. That the decoded data is the "
            "reply is assumed.",
        )
    ),
    "read-shape": register_rule(
        EvidenceRule(
            "service-contracts.client-reply-read",
            "pattern_matched",
            "The call that takes a JavaScript or TypeScript request's reply "
            "(the request call, or the call of a shared helper making it) "
            "is typed any by the TypeScript compiler, and the code reads "
            "members off its value: the member paths read off the variable "
            "it initializes, the names it is destructured into, and the "
            "elements an array method's callback reads are the reply's "
            "fields, as an inline type at the call. That the value read is "
            "the reply is assumed.",
        )
    ),
}

# What a client sends as the body of a request: CARRIES edges from the
# route marked ``side: client`` and ``direction: request``, beside the
# types its handler reads, so the body's fields reach both sides' types.
CLIENT_BODY_RULES = {
    "script-sent": register_rule(
        EvidenceRule(
            "service-contracts.client-body-sent",
            "pattern_matched",
            "The innermost JavaScript or TypeScript function holding a "
            "request with a body (POST, PUT or PATCH) linked to the route "
            "serializes a value (JSON.stringify) whose type the TypeScript "
            "compiler resolves to this declaration of the repository. That "
            "the serialized value is the body is assumed.",
        )
    ),
    "script-mapped": register_rule(
        EvidenceRule(
            "service-contracts.client-body-mapped",
            "pattern_matched",
            "The innermost JavaScript or TypeScript function holding a "
            "request with a body (POST, PUT or PATCH) linked to the route "
            "serializes nothing itself and calls a function that takes a "
            "value of this declaration of the repository and returns an "
            "object literal of its fields under other names, or hands it to "
            "one (``body: ItemToJSON(item)``); the index resolves the call. "
            "That the mapped value is the body is assumed.",
        )
    ),
    "script-parameter": register_rule(
        EvidenceRule(
            "service-contracts.client-body-parameter",
            "pattern_matched",
            "The innermost JavaScript or TypeScript function holding a "
            "request with a body (POST, PUT or PATCH) linked to the route "
            "serializes nothing itself and takes a parameter whose written "
            "type names this declaration of the repository (through type "
            "arguments, arrays and unions); the TypeScript compiler resolves "
            "the name. That the function sends what it is given as the body "
            "is assumed.",
        )
    ),
}
# The HTTP methods whose requests carry a body the server reads.
_BODY_METHODS = {"POST", "PUT", "PATCH"}

# A field of a carried type carries its own type: the edge from the same
# route or destination is marked with the fields followed (``via``).
FIELD_TYPE_RULES = {
    "go": register_rule(
        EvidenceRule(
            "service-contracts.go-field-type",
            "resolved",
            "A type this route or message destination carries has an exported "
            'or embedded field (not tagged json:"-") whose type holds this '
            "type of the module, through pointers, slices, arrays, maps, "
            "channels, type arguments and inline structs; the Go type checker "
            "gives the field's type and its declaration.",
        )
    ),
    "typescript": register_rule(
        EvidenceRule(
            "service-contracts.ts-field-type",
            "resolved",
            "A type this route or message destination carries (a class, an "
            "interface or an object type alias) has a property, or a "
            "constructor parameter property, written with a type that names "
            "this declaration, or extends or implements it; the TypeScript "
            "compiler resolves the names, through arrays, unions, type "
            "arguments and inline object types.",
        )
    ),
    "python": register_rule(
        EvidenceRule(
            "service-contracts.python-field-type",
            "resolved",
            "A class this route or message destination carries annotates an "
            "attribute in its body (not a ClassVar) with a type that names "
            "this class, or derives from it; a scip-python index resolves "
            "each name, and subscripts are read through (list[T], "
            "Optional[T], Annotated[T, ...] give T).",
        )
    ),
}

_GO_FORWARDED_ROUTES = (
    " A module function or method whose parameters the router call takes as "
    "its path (and method, handlers or router) declares the route where it "
    "is called, with the literal path and the handlers that call passes, "
    "through functions passing their own parameters on (a route group type, "
    "a helper looping over paths); a router a wrapper value holds is the one "
    "the function making the value set its field from."
)


ROUTE_RULES = {
    "aspnet-controller": register_rule(
        EvidenceRule(
            "service-contracts.aspnet-controller-route",
            "pattern_matched",
            "A method of an ASP.NET Core controller (a class with "
            "[ApiController], deriving from Controller or ControllerBase, or "
            "named ...Controller) carries [HttpGet], [HttpPost], ... or "
            "[Route] with a literal template, joined with the class's [Route] "
            "templates; [controller], [action] and [area] are replaced. "
            "Conventional routes (MapControllerRoute) are not read, and paths "
            "are matched with the case they are written in.",
        )
    ),
    "aspnet-minimal-api": register_rule(
        EvidenceRule(
            "service-contracts.aspnet-minimal-api-route",
            "pattern_matched",
            "A MapGet, MapPost, MapPut, MapDelete, MapPatch or MapMethods call "
            "with a literal template gives this route, under the literal "
            "prefixes of the MapGroup calls its receiver is built from; a "
            "RouteGroupBuilder or IEndpointRouteBuilder parameter has an "
            "unknown prefix.",
        )
    ),
    "symfony": register_rule(
        EvidenceRule(
            "service-contracts.symfony-route",
            "pattern_matched",
            "A method of a PHP class carries a Route annotation (in its "
            "docblock) or attribute, imported from Symfony's Routing "
            "Annotation or Attribute namespace, whose literal path, joined "
            "with the class's own Route path, and methods give this route; "
            "routes in YAML, XML or PHP config files and the kernel's prefix "
            "are not read.",
        )
    ),
    "laravel": _LARAVEL_RULE,
    "lumen": _LARAVEL_RULE,
    "spring-mvc": register_rule(
        EvidenceRule(
            "service-contracts.spring-route-mapping",
            "pattern_matched",
            "A method of a Spring controller (or an interface) carries a mapping "
            "annotation imported from org.springframework.web.bind.annotation whose "
            "method and literal path, joined with the type's @RequestMapping path, "
            "give this route. The servlet context path, gateways and routes "
            "registered in code are not read.",
        )
    ),
    "flask": register_rule(
        EvidenceRule(
            "service-contracts.flask-route",
            "pattern_matched",
            "A function carries a route decorator of a Flask app or Blueprint "
            "bound once in the file to flask.Flask or flask.Blueprint (or to a "
            "value whose methods the scip-python index resolves to theirs: a "
            "subclass, or a class a factory returns); the "
            "Blueprint's url_prefix is joined, but not the prefix given when it "
            "is registered.",
        )
    ),
    "flask-url-rule": register_rule(
        EvidenceRule(
            "service-contracts.flask-add-url-rule",
            "pattern_matched",
            "An add_url_rule call the scip-python index resolves to Flask's, on "
            "a Flask app or Blueprint, names a view function or View.as_view() "
            "class of the repository; a class view's HTTP methods go to its get, "
            "post, ... methods (its own or a repository base's), else the "
            "methods given, its methods attribute or GET. The Blueprint's "
            "composed prefixes are joined.",
        )
    ),
    "flask-appbuilder": register_rule(
        EvidenceRule(
            "service-contracts.flask-appbuilder-route",
            "pattern_matched",
            "A method decorated with expose, which the scip-python index "
            "resolves to Flask-AppBuilder's, on a view or API class of the "
            "repository (a class reaching one of the library's classes through "
            "its bases), or a ModelRestApi built-in CRUD method, serves this "
            "path under the class's route_base: the attribute, else "
            "/api/<version>/<resource_name> for an API and /<class name> for a "
            "view, as the library builds its blueprints.",
        )
    ),
    "flask-restful": register_rule(
        EvidenceRule(
            "service-contracts.flask-restful-resource",
            "pattern_matched",
            "An Api.add_resource call the scip-python index resolves to "
            "Flask-RESTful's registers a Resource class of the repository at "
            "these URLs; each HTTP method goes to the class's method of that "
            "name (its own or a repository base's). The Api's prefix and the "
            "app or Blueprint it is made with are joined.",
        )
    ),
    "flask-restx": register_rule(
        EvidenceRule(
            "service-contracts.flask-restx-resource",
            "pattern_matched",
            "An add_resource call or a route decorator on a class, which the "
            "scip-python index resolves to Flask-RESTX's (or Flask-RESTPlus's) "
            "Api or Namespace, registers a Resource class of the repository at "
            "these URLs; each HTTP method goes to the class's method of that "
            "name. The Namespace's path (its own or the one add_namespace "
            "gives), the Api's prefix and its app or Blueprint are joined.",
        )
    ),
    "fastapi": register_rule(
        EvidenceRule(
            "service-contracts.fastapi-route",
            "pattern_matched",
            "A function carries a route decorator of a FastAPI app or APIRouter "
            "bound once in the file (or a value whose methods the scip-python "
            "index resolves to theirs: a subclass, or a class a factory "
            "returns); the APIRouter's own prefix is joined, but not "
            "the prefix given to include_router.",
        )
    ),
    "flask-indexed": register_rule(
        EvidenceRule(
            "service-contracts.flask-route-imported-router",
            "pattern_matched",
            "A function carries a route decorator whose receiver the scip-python "
            "index resolves to a Flask app or Blueprint another module binds to "
            "flask.Flask or flask.Blueprint (a Blueprint imported from its "
            "package); the url_prefix it is registered with is joined.",
        )
    ),
    **{
        framework: register_rule(
            EvidenceRule(
                f"service-contracts.{framework}-route",
                "pattern_matched",
                f"A function carries a route decorator of a {name} app or "
                f"Blueprint bound once in the file to {framework}.{app} or "
                f"{framework}.Blueprint (Flask's API: route defaults to GET); "
                "the Blueprint's url_prefix is joined, or the one it is "
                f"registered with ({mount}) in its place.",
            )
        )
        for framework, name, app, mount in (
            ("quart", "Quart", "Quart", "register_blueprint"),
            ("sanic", "Sanic", "Sanic", "app.blueprint"),
        )
    },
    **{
        f"{framework}-indexed": register_rule(
            EvidenceRule(
                f"service-contracts.{framework}-route-imported-router",
                "pattern_matched",
                "A function carries a route decorator whose receiver the "
                f"scip-python index resolves to a {name} app or Blueprint "
                "another module binds; the url_prefix it is registered with "
                "is joined.",
            )
        )
        for framework, name in (("quart", "Quart"), ("sanic", "Sanic"))
    },
    "aiohttp": register_rule(
        EvidenceRule(
            "service-contracts.aiohttp-route",
            "pattern_matched",
            "An aiohttp server route: a decorator of a RouteTableDef, a call of "
            "app.router.add_get/add_post/.../add_route/add_view, or a route "
            "definition (web.get(...), web.route(...), ...) given to "
            "app.add_routes, on an Application or RouteTableDef imported from "
            "aiohttp.web and bound once; joined with the prefixes add_subapp "
            "mounts the application at.",
        )
    ),
    "aiohttp-indexed": register_rule(
        EvidenceRule(
            "service-contracts.aiohttp-route-imported-router",
            "pattern_matched",
            "A route decorator whose receiver the scip-python index resolves to "
            "an aiohttp RouteTableDef another module binds; the prefixes its "
            "application is mounted at are joined.",
        )
    ),
    "fastapi-indexed": register_rule(
        EvidenceRule(
            "service-contracts.fastapi-route-imported-router",
            "pattern_matched",
            "A function carries a route decorator whose receiver the scip-python "
            "index resolves to a FastAPI app or APIRouter another module binds; "
            "the router's own prefix and the prefixes it is included with are "
            "joined.",
        )
    ),
    "hono-indexed": register_rule(
        EvidenceRule(
            "service-contracts.hono-route",
            "pattern_matched",
            "A call the scip-typescript index resolves to a Hono route method "
            "(get, post, put, patch, delete, options, all) with a handler "
            "argument declares this path, joined with the app's basePath and "
            "the paths it is mounted at with route.",
        )
    ),
    "fastify": register_rule(
        EvidenceRule(
            "service-contracts.fastify-route",
            "pattern_matched",
            "A route method (get, post, ..., all, route) called on a Fastify "
            "instance, which the scip-typescript index resolves the method to or "
            "which is the first parameter of a plugin the repository registers "
            "or @fastify/autoload loads, declares this path under the prefixes "
            "the plugin is registered with.",
        )
    ),
    "django-rest-framework": register_rule(
        EvidenceRule(
            "service-contracts.drf-router-route",
            "pattern_matched",
            "A ViewSet registered on a router the scip-python index resolves to "
            "Django REST framework's has the routes SimpleRouter generates for "
            "its actions (list, create, retrieve, update, partial_update, "
            "destroy and @action methods), read from its class and the DRF "
            "classes among its bases; the patterns of the URLconf entries "
            "including router.urls are joined.",
        )
    ),
    "django": register_rule(
        EvidenceRule(
            "service-contracts.django-urlconf-route",
            "pattern_matched",
            "A URLconf entry the scip-python index resolves to Django's path, "
            "re_path or url names a view the index resolves to a function or "
            "class of the repository; the patterns of the includes that reach "
            "its URLconf are joined. A function view takes every method; a "
            "class-based view (as_view) has one route per HTTP method handler: "
            "methods named get, post, ... of the class or its repository "
            "bases, and the handlers of Django's and DRF's generic views "
            "among its bases (a DRF generic handler goes to the action the "
            "class overrides, such as retrieve).",
        )
    ),
    "falcon": register_rule(
        EvidenceRule(
            "service-contracts.falcon-add-route",
            "pattern_matched",
            "An add_route call the scip-python index resolves to Falcon's App "
            "(or API) routes this URI template to a resource the index "
            "resolves to a repository class (a constructor call, written there "
            "or bound once in the scope); each HTTP method goes to its "
            "responder on_<method> (with the suffix, on_<method>_<suffix>), "
            "the class's own or a repository base's.",
        )
    ),
    "tornado": register_rule(
        EvidenceRule(
            "service-contracts.tornado-rule",
            "pattern_matched",
            "A rule tuple or url()/URLSpec call names a repository class the "
            "scip-python index resolves, whose bases reach Tornado's "
            "RequestHandler or WebSocketHandler; its pattern, a regular "
            "expression Tornado anchors, is read with each group as a "
            "parameter. Each HTTP method goes to the class's method of that "
            "name (its own or a repository base's); a WebSocket handler is "
            "reached by GET.",
        )
    ),
    "express-indexed": register_rule(
        EvidenceRule(
            "service-contracts.express-route-resolved-method",
            "pattern_matched",
            "A call the scip-typescript index resolves to an Express router "
            "method (get, post, ..., all of IRouter, Application or an "
            "IRoute chain from route(path)) with a handler argument declares "
            "this path; prefixes given to use are joined.",
        )
    ),
    "ts-rest-indexed": register_rule(
        EvidenceRule(
            "service-contracts.ts-rest-route",
            "pattern_matched",
            "A call of a ts-rest server, which the scip-typescript index "
            "resolves to a server package of ts-rest (router of initServer or "
            "tsr, createNextHandler, createLambdaHandler, tsRestHandler, ...), "
            "given a contract and an implementation object implements the "
            "contract: each member of the implementation holding a function "
            "handles the route of the same key, whose method and path the "
            "contract declares (routes made with router of @ts-rest/core's "
            "initContract, followed through names, member reads and imports "
            "by the index; pathPrefix options are joined).",
        )
    ),
    "express-indexed-access-path": register_rule(
        EvidenceRule(
            "service-contracts.express-route-access-path",
            "pattern_matched",
            "A call Jelly's access-path patterns match as a route method (get, "
            "post, ..., all) of an Express app (express()) or Router, or of a "
            "route(path) chain on one, with a handler argument declares this "
            "path: the app or router flows from express to the call across "
            "modules and parameters (a routes module given the app). Prefixes "
            "given to use are joined.",
        )
    ),
    "koa-router-indexed": register_rule(
        EvidenceRule(
            "service-contracts.koa-router-route",
            "pattern_matched",
            "A call the scip-typescript index resolves to a koa-router Router "
            "method (get, post, put, patch, del, delete, all) with a handler "
            "argument declares this path, joined with the router's prefix "
            "option and the paths it is mounted at with use.",
        )
    ),
    "express": register_rule(
        EvidenceRule(
            "service-contracts.express-route",
            "pattern_matched",
            "A method call (get, post, ..., all) on an Express app or Router bound "
            "once in the file from the express module declares this path; a "
            "prefix given to app.use is not read.",
        )
    ),
    "nestjs": register_rule(
        EvidenceRule(
            "service-contracts.nestjs-route",
            "pattern_matched",
            "A method of a class decorated @Controller(path) carries a route "
            "decorator (@Get, @Post, ..., @All) imported from @nestjs/common; "
            "the literal controller and method paths are joined under the "
            "package's single literal setGlobalPrefix, if any. Versioned "
            "routes, RouterModule paths and prefixes with exclusions are not "
            "read.",
        )
    ),
    "go-net-http": register_rule(
        EvidenceRule(
            "service-contracts.go-handle-func",
            "pattern_matched",
            "A HandleFunc or Handle call in a file importing net/http or "
            "gorilla/mux declares this path, with methods from a chained "
            ".Methods(...) or a Go 1.22 'METHOD /path' pattern; a base path "
            "variable before the path is assumed to add no segments.",
        )
    ),
    "gorilla-mux": register_rule(
        EvidenceRule(
            "service-contracts.gorilla-mux-route",
            "pattern_matched",
            "A Handle or HandleFunc call (path, handler) on a gorilla/mux "
            "Router declares this path, with the methods of a Methods(...) "
            "call on the Route it returns (any method without one); so does "
            "a Handler or HandlerFunc call on the Route a Path(path) or "
            "PathPrefix(prefix) call returns, a PathPrefix route matching "
            "every path under its prefix, with the methods of Methods(...) "
            "calls on that Route before or after it. "
            "The Go type checker types the receiver as the library's Router, "
            "so the router is known by its type, not its name. Its prefix "
            "follows the router through the variable or struct field it is "
            "assigned to and the PathPrefix/Path(...).Subrouter() calls it is "
            "made by; a router a library constructor returns adds no prefix. "
            "A handler argument that calls a module function wrapping another "
            "(auth(handler)) is that inner function.",
        )
    ),
    "httprouter": register_rule(
        EvidenceRule(
            "service-contracts.httprouter-route",
            "pattern_matched",
            "A GET/POST/PUT/PATCH/DELETE/HEAD/OPTIONS call (path, handle) or a "
            "Handle/Handler/HandlerFunc call (method, path, handler) on a "
            "julienschmidt/httprouter Router declares this path. The Go type "
            "checker types the receiver as the library's Router, so the "
            "router is known by its type, not its name." + _GO_FORWARDED_ROUTES,
        )
    ),
    "gin": register_rule(
        EvidenceRule(
            "service-contracts.gin-route",
            "pattern_matched",
            "A GET/POST/PUT/PATCH/DELETE/HEAD/OPTIONS, Any, Handle or Match "
            "call on a Gin Engine, RouterGroup, IRouter or IRoutes declares "
            "this path, the handler last; Group joins its prefix and Use "
            "keeps it. "
            "The Go type checker types the receiver as a router of the library, "
            "so the router is known by its type, not its name. Its prefix "
            "follows the router through the variable or struct field it is "
            "assigned to, the call it is, a parameter of the module's own "
            "function that callers pass it to, or a func literal's parameter; "
            "a root router adds no prefix, and one no assignment or caller "
            "gives adds an unknown base. The handler is the module function "
            "or method the handler argument names or calls." + _GO_FORWARDED_ROUTES,
        )
    ),
    "echo": register_rule(
        EvidenceRule(
            "service-contracts.echo-route",
            "pattern_matched",
            "A GET/POST/PUT/PATCH/DELETE/HEAD/OPTIONS, Any, Add or Match call "
            "on an Echo or echo Group declares this path, the handler first; "
            "Group joins its prefix. "
            "The Go type checker types the receiver as a router of the library, "
            "so the router is known by its type, not its name. Its prefix "
            "follows the router through the variable or struct field it is "
            "assigned to, the call it is, a parameter of the module's own "
            "function that callers pass it to, or a func literal's parameter; "
            "a root router adds no prefix, and one no assignment or caller "
            "gives adds an unknown base. The handler is the module function "
            "or method the handler argument names or calls." + _GO_FORWARDED_ROUTES,
        )
    ),
    "chi": register_rule(
        EvidenceRule(
            "service-contracts.chi-route",
            "pattern_matched",
            "A Get/Post/Put/Patch/Delete/Head/Options/Connect/Trace, Method, "
            "MethodFunc, Handle or HandleFunc call on a chi Mux or Router "
            "declares this path; Route joins its prefix (for the router it "
            "returns and its func literal's, written there or returned by a "
            "module function called there), With and Group keep it. "
            "The Go type checker types the receiver as a router of the library, "
            "so the router is known by its type, not its name. Its prefix "
            "follows the router through the variable or struct field it is "
            "assigned to, the call it is, a parameter of the module's own "
            "function that callers pass it to, or a func literal's parameter; "
            "a root router adds no prefix, and one no assignment or caller "
            "gives adds an unknown base. The handler is the module function "
            "or method the handler argument names or calls." + _GO_FORWARDED_ROUTES,
        )
    ),
    "fiber": register_rule(
        EvidenceRule(
            "service-contracts.fiber-route",
            "pattern_matched",
            "A Get/Head/Post/Put/Delete/Connect/Options/Trace/Patch, All or "
            "Add call on a Fiber App, Group or Router (v2: the handler last; "
            "v3: the handler first), or a verb of the Register a v3 "
            "Route(path) returns, declares this path; Group and v3 Route join "
            "their prefix, and v2 Route joins it for its func literal's "
            "router. "
            "The Go type checker types the receiver as a router of the library, "
            "so the router is known by its type, not its name. Its prefix "
            "follows the router through the variable or struct field it is "
            "assigned to, the call it is, a parameter of the module's own "
            "function that callers pass it to, or a func literal's parameter; "
            "a root router adds no prefix, and one no assignment or caller "
            "gives adds an unknown base. The handler is the module function "
            "or method the handler argument names or calls." + _GO_FORWARDED_ROUTES,
        )
    ),
    "huma": register_rule(
        EvidenceRule(
            "service-contracts.huma-route",
            "pattern_matched",
            "A Huma operation: a call given a huma.Operation and then its "
            "handler (huma.Register, or a module function wrapping it), whose "
            "Method and Path the Operation literal sets, or a huma.Get/Post/"
            "Put/Patch/Delete/Head call (api, path, handler). The Go type "
            "checker types the Operation and the API, so neither is known by "
            "its name. The prefix is the router's an API is made from (a "
            "call returning a huma.API given an echo, chi, gin, Fiber or "
            "gorilla router: Huma's adapters, or a module function making "
            "one), followed as for that router; an API not followed adds an "
            "unknown base.",
        )
    ),
    "go-own-router": register_rule(
        EvidenceRule(
            "service-contracts.go-own-router-route",
            "pattern_matched",
            "A router the module writes itself: a method of a module type "
            "serving HTTP (a ServeHTTP(http.ResponseWriter, *http.Request) "
            "method, as the Go type checker reads it) taking two strings and "
            "handlers, one string an HTTP method wherever a caller writes "
            "one and the other a path; or routes kept as struct records "
            "whose fields such a call or a known router call registers "
            "later, read where each record is made from what its fields are "
            "made of (the making function's parameters, constants, the "
            "fields of the value it is called on). A group's func literal "
            "gets the prefix the record the group makes sets; calls through "
            "an interface reach each module method the type checker says "
            "implements it. The router's own prefix is not known: an unknown "
            "base before each path." + _GO_FORWARDED_ROUTES,
        )
    ),
    "grpc-http-annotation": register_rule(
        EvidenceRule(
            "service-contracts.grpc-http-annotation-route",
            "pattern_matched",
            "The rpc's google.api.http option, read by protoc from the "
            ".proto file's descriptor (grpc-gateway and Kratos generate an "
            "HTTP handler for it), maps this method and path template to the "
            "rpc; additional_bindings give more routes. The gRPC method "
            "handles the route.",
        )
    ),
    "nitro": register_rule(
        EvidenceRule(
            "service-contracts.nitro-route",
            "pattern_matched",
            "A file under the api or routes directory of a Nuxt server "
            "directory (server, or a literal serverDir in nuxt.config) or a "
            "Nitro source directory (nitro.config) serves the path its file "
            "path names: [x] is a variable, [...x] the rest of the path, index "
            "its directory, api files under a literal apiBaseURL or /api; a "
            ".get/.post/... suffix restricts the method. Its default export "
            "handles the route, so the route belongs to the file.",
        )
    ),
    "trpc": register_rule(
        EvidenceRule(
            "service-contracts.trpc-procedure",
            "pattern_matched",
            "In a package depending on @trpc/server, a router (a call with one "
            "object literal of procedures, routers and nested objects of them, "
            "or mergeRouters) that no other includes roots the procedure paths "
            "its keys lead to; a query is GET and a mutation POST at the "
            "adapter's one literal endpoint, else under an unknown base. The "
            "declaration around the procedure handles it.",
        )
    ),
    "ninja": register_rule(
        EvidenceRule(
            "service-contracts.django-ninja-route",
            "pattern_matched",
            "A function decorated with get, post, put, patch or delete of a "
            "Django Ninja NinjaAPI or Router (imported from ninja) declares "
            "this path, joined with the prefixes add_router mounts the Router "
            "at (the Router given, or named by its dotted path); the Django "
            "URL the API is included under is not read, so the base is "
            "unknown.",
        )
    ),
    "ninja-indexed": register_rule(
        EvidenceRule(
            "service-contracts.django-ninja-route-imported-router",
            "pattern_matched",
            "A route decorator whose receiver the scip-python index resolves "
            "to a Django Ninja Router another module binds; the prefixes "
            "add_router mounts it at are joined.",
        )
    ),
    "litestar": register_rule(
        EvidenceRule(
            "service-contracts.litestar-route",
            "pattern_matched",
            "A function decorated with Litestar's get, post, put, patch, delete, "
            "head or route (imported from litestar) declares this path (each "
            "of a list), under the path of the Controller class it is a "
            "method of and of the Routers listing it in route_handlers, "
            "resolved through the file's imports.",
        )
    ),
    "starlette": register_rule(
        EvidenceRule(
            "service-contracts.starlette-route",
            "pattern_matched",
            "A Route call (from starlette.routing) declares this path and its "
            "methods (a function endpoint without methods serves GET, an "
            "HTTPEndpoint class the methods it defines), under the paths of "
            "the Mounts holding it through Router and Starlette apps, lists "
            "and the names binding them, resolved through the file's imports.",
        )
    ),
    "hapi": register_rule(
        EvidenceRule(
            "service-contracts.hapi-route",
            "pattern_matched",
            "In a package depending on @hapi/hapi or hapi, a route call with an "
            "object literal holding path and method (or a list of them) "
            "declares this route; a named function of the file given as its "
            "handler (or options/config handler) handles it, else the file. "
            "The routes prefix a plugin of this file is registered with "
            "(server.register or a glue manifest, the plugin a relative "
            "module path) is joined.",
        )
    ),
    "nextjs": register_rule(
        EvidenceRule(
            "service-contracts.nextjs-route",
            "pattern_matched",
            "A file under pages/api (any method, handled by its default "
            "export) or an app/**/route.{js,ts} file (one route per exported "
            "HTTP verb) of a package depending on next declares this path, "
            "from its directories: [x] is a variable, [...x] and [[...x]] "
            "the rest of the path, route groups and parallel slots add no "
            "segment, and a literal basePath in next.config prefixes it.",
        )
    ),
    "sveltekit": register_rule(
        EvidenceRule(
            "service-contracts.sveltekit-route",
            "pattern_matched",
            "A src/routes/**/+server.{js,ts} file of a package depending on "
            "@sveltejs/kit declares this path, one route per exported HTTP "
            "verb (an exported fallback handles any method), from its "
            "directories: [x] and [x=matcher] are variables, [...x] the "
            "rest of the path, [[x]] an optional segment, groups add no "
            "segment, and a literal paths.base in svelte.config prefixes it.",
        )
    ),
    "spring-websocket": register_rule(
        EvidenceRule(
            "service-contracts.spring-websocket-endpoint",
            "pattern_matched",
            "A method with a StompEndpointRegistry or WebSocketHandlerRegistry "
            "parameter (from org.springframework.web.socket.config.annotation) "
            "calls addEndpoint or addHandler on it with this literal path; the "
            "route is the WebSocket handshake (GET), under the servlet context "
            "path, handled by that method. SockJS fallback paths below it are "
            "not listed.",
        )
    ),
    "jakarta-websocket": register_rule(
        EvidenceRule(
            "service-contracts.jakarta-websocket-endpoint",
            "pattern_matched",
            "A class carries @ServerEndpoint (javax or jakarta "
            ".websocket.server) with this literal path; the route is the "
            "WebSocket handshake (GET), under the servlet context path, "
            "handled by the class.",
        )
    ),
    "openapi-spring": register_rule(
        EvidenceRule(
            "service-contracts.openapi-spring-route",
            "pattern_matched",
            "An OpenAPI operation is generated into a Spring interface by an "
            "openapi-generator execution (generator spring, version 7 or later, "
            "interfaceOnly, no base path on the interface) of the Maven plugin "
            "in a pom.xml or the Gradle plugin in a build.gradle(.kts) of the "
            "repository, and a controller implementing that "
            "interface overrides the operation's method; the path is the "
            "operation's, joined with the controller's @RequestMapping path and "
            "the servlet context path.",
        )
    ),
}


def _imports_sql_client(language, content):
    """Whether a source file imports a SQL client or driver."""
    if language == "python":
        return any(
            re.search(
                rb"^\s*(?:from|import)\s+" + re.escape(m.encode()) + rb"\b",
                content,
                re.MULTILINE,
            )
            for m in PYTHON_SQL_MODULES
        )
    if language == "go":
        return any(f'"{p}'.encode() in content for p in GO_SQL_PACKAGES)
    return any(
        f"{q}{m}{q}".encode() in content for m in SCRIPT_SQL_MODULES for q in "'\""
    )


def _message_rule(rule_id, description):
    return register_rule(EvidenceRule(rule_id, "pattern_matched", description))


_SAME_NAME = (
    " Publishers and consumers meet at the destination node with the same "
    "broker and name; consumer groups, brokers and clusters are not checked."
)
_ACCESS_PATH = (
    " The call is found by Jelly's access-path patterns (js_callgraph."
    "pattern_matches): its receiver flows from the library's export through "
    "the calls named, across modules, helpers and awaits, where the file "
    "itself binds no name to the client."
)

_TYPED = (
    " The receiver's type comes from the TypeScript compiler (a constructor "
    "parameter, field or helper return declared or inferred as the "
    "library's client type), in this file or another."
)


def _endpoint_rule(endpoint):
    """The MESSAGE_RULES rule of a MessageEndpoint: its client's own rule,
    or the variant for how the site was found (``found_by``)."""
    if endpoint.found_by:
        return MESSAGE_RULES[(endpoint.client, endpoint.role, endpoint.found_by)]
    return MESSAGE_RULES[(endpoint.client, endpoint.role)]


MESSAGE_RULES = {
    ("spring-kafka", "publish"): _message_rule(
        "service-contracts.spring-kafka-send",
        "KafkaTemplate.send names this topic as a literal or folded value, or "
        "as the first argument of a ProducerRecord, on a name declared only "
        "with the Spring KafkaTemplate type." + _SAME_NAME,
    ),
    ("spring-kafka", "consume"): _message_rule(
        "service-contracts.spring-kafka-listener",
        "A method carries @KafkaListener from org.springframework.kafka whose "
        "topics name this topic." + _SAME_NAME,
    ),
    ("spring-amqp", "publish"): _message_rule(
        "service-contracts.spring-amqp-send",
        "RabbitTemplate.convertAndSend or send with an exchange and routing key "
        "names this exchange/key destination." + _SAME_NAME,
    ),
    ("spring-amqp", "consume"): _message_rule(
        "service-contracts.spring-rabbit-listener",
        "A method carries @RabbitListener whose queues include this queue; it "
        "receives the default exchange's messages keyed with the queue name."
        + _SAME_NAME,
    ),
    ("kafka-python", "publish"): _message_rule(
        "service-contracts.kafka-python-send",
        "send on a name bound once to kafka.KafkaProducer names this topic."
        + _SAME_NAME,
    ),
    ("boto3", "publish"): _message_rule(
        "service-contracts.aws-boto3-send",
        "A boto3 SQS send_message/send_message_batch with QueueUrl, SNS "
        "publish/publish_batch with TopicArn or TargetArn, or send on a Queue "
        "or Topic of a boto3 sqs/sns resource, names this queue or topic: the "
        "last segment of the queue URL or ARN, the QueueName/Name it is looked "
        "up by, or the template value of the environment variable it reads "
        "(see aws-lambda-consume). An EventBridge put_events entry (a dict "
        "with Source and DetailType, in a file calling put_events) publishes "
        "'source detail-type', each value a variable of the function may "
        "hold." + _SAME_NAME,
    ),
    ("boto3", "consume"): _message_rule(
        "service-contracts.aws-boto3-receive",
        "A boto3 SQS receive_message with QueueUrl, or receive_messages on a "
        "Queue of a boto3 sqs resource, names this queue." + _SAME_NAME,
    ),
    ("aws-sdk-js", "publish"): _message_rule(
        "service-contracts.aws-sdk-js-send",
        "An AWS SDK for JavaScript SendMessageCommand, SendMessageBatchCommand "
        "or PublishCommand (@aws-sdk/client-sqs, @aws-sdk/client-sns), or a "
        "sendMessage/sendMessageBatch/publish/publishBatch call, with a "
        "QueueUrl or TopicArn property that names this queue or topic. An "
        "EventBridge entry (an object with Source and DetailType, in a file "
        "calling PutEventsCommand or putEvents) publishes 'source "
        "detail-type'." + _SAME_NAME,
    ),
    ("aws-sdk-js", "consume"): _message_rule(
        "service-contracts.aws-sdk-js-receive",
        "An AWS SDK for JavaScript ReceiveMessageCommand or receiveMessage "
        "call with a QueueUrl property that names this queue." + _SAME_NAME,
    ),
    ("sqs-consumer", "consume"): _message_rule(
        "service-contracts.sqs-consumer",
        "sqs-consumer's Consumer.create with a queueUrl that names this queue."
        + _SAME_NAME,
    ),
    ("aws-sdk-go", "publish"): _message_rule(
        "service-contracts.aws-sdk-go-send",
        "An aws-sdk-go (v1 or v2) sqs.SendMessageInput or SendMessageBatchInput "
        "literal with a QueueUrl, or sns.PublishInput/PublishBatchInput with a "
        "TopicArn or TargetArn, that names this queue or topic, as the Go type "
        "checker reads it; or an eventbridge PutEventsRequestEntry with Source "
        "and DetailType." + _SAME_NAME,
    ),
    ("aws-sdk-go", "consume"): _message_rule(
        "service-contracts.aws-sdk-go-receive",
        "An aws-sdk-go (v1 or v2) sqs.ReceiveMessageInput literal with a "
        "QueueUrl that names this queue." + _SAME_NAME,
    ),
    ("aws-lambda", "consume"): _message_rule(
        "service-contracts.aws-lambda-consume",
        "A CloudFormation, SAM or Serverless Framework template subscribes "
        "this Lambda handler to the queue or topic: an SQS or SNS event "
        "source, an AWS::Lambda::EventSourceMapping or an AWS::SNS::"
        "Subscription with protocol lambda; or to EventBridge events: a rule "
        "(SAM EventBridgeRule/CloudWatchEvent, Serverless eventBridge, an "
        "AWS::Events::Rule target, CDK events.Rule) whose pattern lists exact "
        "sources and detail types, '*' where it leaves one open. The handler "
        "is the function the "
        "Handler names in the function's code directory (Go: the function "
        "passed to lambda.Start). A queue or topic declared in the template is "
        "named by its QueueName/TopicName, else its logical id." + _SAME_NAME,
    ),
    ("eventbridge-target", "consume"): _message_rule(
        "service-contracts.aws-eventbridge-target",
        "A template's EventBridge rule targets the queue or topic this site "
        "consumes, so the site receives the events the rule's pattern "
        "matches (destination 'source detail-type')." + _SAME_NAME,
    ),
    ("sns-subscription", "consume"): _message_rule(
        "service-contracts.aws-sns-to-sqs",
        "A template subscribes the queue this site consumes to the topic "
        "(protocol sqs), so the site receives what the topic publishes." + _SAME_NAME,
    ),
    ("kafka-python", "consume"): _message_rule(
        "service-contracts.kafka-python-consumer",
        "kafka.KafkaConsumer is constructed with this topic." + _SAME_NAME,
    ),
    ("confluent-kafka", "publish"): _message_rule(
        "service-contracts.confluent-kafka-produce",
        "produce on a name bound once to confluent_kafka.Producer (or "
        "SerializingProducer) names this topic." + _SAME_NAME,
    ),
    ("confluent-kafka", "consume"): _message_rule(
        "service-contracts.confluent-kafka-subscribe",
        "subscribe on a name bound once to confluent_kafka.Consumer (or "
        "DeserializingConsumer) lists this topic." + _SAME_NAME,
    ),
    ("aiokafka", "publish"): _message_rule(
        "service-contracts.aiokafka-send",
        "send, send_and_wait or send_batch on a name bound once to "
        "aiokafka.AIOKafkaProducer names this topic." + _SAME_NAME,
    ),
    ("faststream", "publish"): _message_rule(
        "service-contracts.faststream-publish",
        "scip-python resolves the call to FastStream's publish (or "
        "publish_batch, request) on a Kafka, RabbitMQ, NATS or Redis broker, "
        "to a publisher object's publish, or the function's decorator to "
        "@broker.publisher, and the destination its arguments name, with "
        "the router's prefix, is this text." + _SAME_NAME,
    ),
    ("faststream", "consume"): _message_rule(
        "service-contracts.faststream-subscriber",
        "scip-python resolves the function's decorator to FastStream's "
        "@broker.subscriber on a Kafka, RabbitMQ, NATS or Redis broker or "
        "router, and the destination its arguments name, with the router's "
        "prefix, is this text." + _SAME_NAME,
    ),
    ("faust", "publish"): _message_rule(
        "service-contracts.faust-send",
        "scip-python resolves the call to Faust's send on a topic described "
        "by app.topic(names), on an agent (send, cast, ask, map, ...), or "
        "to App.send(channel), or the topic is in an agent's sink list, and "
        "the topic is this text." + _SAME_NAME,
    ),
    ("faust", "consume"): _message_rule(
        "service-contracts.faust-agent",
        "scip-python resolves the function's decorator to Faust's "
        "App.agent, and its channel is this topic: an app.topic(names), a "
        "topic name, or, given none, <app id>-<agent name>." + _SAME_NAME,
    ),
    ("aiokafka", "consume"): _message_rule(
        "service-contracts.aiokafka-consumer",
        "aiokafka.AIOKafkaConsumer is constructed with this topic, or "
        "subscribe on a name bound once to one lists it." + _SAME_NAME,
    ),
    ("aio-pika", "publish"): _message_rule(
        "service-contracts.aio-pika-publish",
        "publish on an aio-pika exchange (a channel's default_exchange, or a "
        "name bound once to declare_exchange/get_exchange), in a file "
        "importing aio_pika, names this exchange and routing key." + _SAME_NAME,
    ),
    ("aio-pika", "consume"): _message_rule(
        "service-contracts.aio-pika-consume",
        "consume or iterator on a name bound once to declare_queue/get_queue, "
        "in a file importing aio_pika, consumes a queue that receives this "
        "destination: the default exchange keyed with the queue name, or a "
        "bind of that queue in the same file." + _SAME_NAME,
    ),
    ("pika", "publish"): _message_rule(
        "service-contracts.pika-publish",
        "basic_publish in a file importing pika names this exchange and routing "
        "key." + _SAME_NAME,
    ),
    ("pika", "consume"): _message_rule(
        "service-contracts.pika-consume",
        "basic_consume in a file importing pika consumes a queue that receives "
        "this destination: the default exchange keyed with the queue name, or "
        "a queue_bind of that queue in the same file." + _SAME_NAME,
    ),
    ("kafka-go", "publish"): _message_rule(
        "service-contracts.kafka-go-writer",
        "A segmentio/kafka-go Writer, WriterConfig or Message literal (its "
        "type resolved by go/types) whose Topic has this value names this "
        "topic; the producer is where the literal is written." + _SAME_NAME,
    ),
    ("kafka-go", "consume"): _message_rule(
        "service-contracts.kafka-go-reader",
        "A segmentio/kafka-go ReaderConfig literal (its type resolved by "
        "go/types) whose Topic or GroupTopics has this value names this topic; "
        "the consumer is where the literal is written." + _SAME_NAME,
    ),
    ("sarama", "publish"): _message_rule(
        "service-contracts.sarama-producer-message",
        "A sarama ProducerMessage literal (its type resolved by go/types) "
        "whose Topic has this value names this topic." + _SAME_NAME,
    ),
    ("sarama", "consume"): _message_rule(
        "service-contracts.sarama-consume",
        "ConsumePartition(topic, ...) or ConsumerGroup.Consume(ctx, "
        "[]string{...}, handler), methods go/types resolves to sarama, names "
        "this topic." + _SAME_NAME,
    ),
    ("confluent-kafka-go", "publish"): _message_rule(
        "service-contracts.confluent-kafka-go-produce",
        "A confluent-kafka-go TopicPartition literal (its type resolved by "
        "go/types) whose Topic has this value names this topic." + _SAME_NAME,
    ),
    ("confluent-kafka-go", "consume"): _message_rule(
        "service-contracts.confluent-kafka-go-subscribe",
        "Subscribe(topic, ...) or SubscribeTopics([]string{...}, ...), methods "
        "go/types resolves to confluent-kafka-go, names this topic; a topic "
        "starting with ^ is a pattern and is not read." + _SAME_NAME,
    ),
    ("go-queue", "publish"): _message_rule(
        "service-contracts.go-queue-pusher",
        "go-queue's kq.NewPusher(brokers, topic), a function go/types resolves "
        "to github.com/zeromicro/go-queue/kq, publishes to this topic: the "
        "topic argument's value, or the value the configuration documents "
        "set at the key of the configuration field it reads." + _SAME_NAME,
    ),
    ("go-queue", "consume"): _message_rule(
        "service-contracts.go-queue-queue",
        "go-queue's kq.MustNewQueue(conf, handler) or NewQueue, functions "
        "go/types resolves to github.com/zeromicro/go-queue/kq, consume the "
        "Topic of conf, a KqConf field of the configuration the service "
        "loads: the value its configuration documents set at that field's "
        "Topic key." + _SAME_NAME,
    ),
    ("amqplib", "publish"): _message_rule(
        "service-contracts.amqplib-publish",
        "publish(exchange, routingKey, ...) or sendToQueue(queue, ...) (the "
        "default exchange keyed with the queue name), in a file importing "
        "amqplib, on a name bound to an amqplib channel: assigned "
        "createChannel() or createConfirmChannel() everywhere in the file, or "
        "the channel parameter of its callback or .then, names this exchange "
        "and routing key." + _SAME_NAME,
    ),
    ("amqplib", "consume"): _message_rule(
        "service-contracts.amqplib-consume",
        "consume(queue, ...) on an amqplib channel, in a file importing "
        "amqplib, consumes a queue that receives this destination: the default "
        "exchange keyed with the queue name, or a bindQueue of that queue in "
        "the same file." + _SAME_NAME,
    ),
    ("amqplib", "publish", "access-path"): _message_rule(
        "service-contracts.amqplib-publish-access-path",
        "publish(exchange, routingKey, ...) or sendToQueue(queue, ...) (the "
        "default exchange keyed with the queue name) on the createChannel() or "
        "createConfirmChannel() of an amqplib connect() names this exchange and "
        "routing key." + _ACCESS_PATH + _SAME_NAME,
    ),
    ("amqplib", "consume", "access-path"): _message_rule(
        "service-contracts.amqplib-consume-access-path",
        "consume(queue, ...) on the createChannel() or createConfirmChannel() "
        "of an amqplib connect() consumes a queue that receives this "
        "destination: the default exchange keyed with the queue name, or a "
        "bindQueue of that queue in the same file." + _ACCESS_PATH + _SAME_NAME,
    ),
    ("nestjs-microservices", "consume"): _message_rule(
        "service-contracts.nestjs-message-pattern",
        "A method of a class decorated @Controller (@nestjs/common) carries "
        "@MessagePattern(pattern) or @EventPattern(pattern) from "
        "@nestjs/microservices; the destination is message: or event: and "
        "the pattern as Nest's transformPatternToRoute writes it (object keys "
        "sorted)." + _SAME_NAME,
    ),
    ("nestjs-microservices", "publish"): _message_rule(
        "service-contracts.nestjs-client-send",
        "send(pattern, ...) (a message) or emit(pattern, ...) (an event) on a "
        "name declared in the file only with a ClientProxy type from "
        "@nestjs/microservices (ClientProxy, ClientKafka, ClientRMQ and the "
        "like) names this pattern." + _SAME_NAME,
    ),
    ("nestjs-microservices", "publish", "symbol"): _message_rule(
        "service-contracts.nestjs-client-send-symbol",
        "send(pattern, ...) (a message) or emit(pattern, ...) (an event) whose "
        "method the SCIP index resolves to a client of @nestjs/microservices "
        "(ClientProxy or a transport client such as ClientKafka), on a client "
        "the file itself does not declare, names this pattern." + _SAME_NAME,
    ),
    ("kafkajs", "publish"): _message_rule(
        "service-contracts.kafkajs-send",
        "send({topic}) or sendBatch({topicMessages: [{topic}]}) on a name that "
        "every assignment in the file binds to producer() of a kafkajs Kafka "
        "names this topic." + _SAME_NAME,
    ),
    ("kafkajs", "consume"): _message_rule(
        "service-contracts.kafkajs-subscribe",
        "subscribe({topic}) or subscribe({topics: [...]}) on a name that every "
        "assignment in the file binds to consumer() of a kafkajs Kafka names "
        "this topic." + _SAME_NAME,
    ),
    ("kafkajs", "publish", "access-path"): _message_rule(
        "service-contracts.kafkajs-send-access-path",
        "send({topic}) or sendBatch({topicMessages: [{topic}]}) on the "
        "producer() of a kafkajs Kafka names this topic." + _ACCESS_PATH + _SAME_NAME,
    ),
    ("kafkajs", "consume", "access-path"): _message_rule(
        "service-contracts.kafkajs-subscribe-access-path",
        "subscribe({topic}) or subscribe({topics: [...]}) on the consumer() of "
        "a kafkajs Kafka names this topic." + _ACCESS_PATH + _SAME_NAME,
    ),
    ("kafkajs", "publish", "symbol"): _message_rule(
        "service-contracts.kafkajs-send-symbol",
        "send({topic}) or sendBatch({topicMessages: [{topic}]}) whose method "
        "the SCIP index resolves to a kafkajs Producer (its Sender or "
        "Transaction type), on a receiver the file does not bind itself, "
        "names this topic." + _TYPED + _SAME_NAME,
    ),
    ("kafkajs", "consume", "symbol"): _message_rule(
        "service-contracts.kafkajs-subscribe-symbol",
        "subscribe({topic}) or subscribe({topics: [...]}) whose method the "
        "SCIP index resolves to a kafkajs Consumer, on a receiver the file "
        "does not bind itself, names this topic." + _TYPED + _SAME_NAME,
    ),
    ("amqplib", "publish", "symbol"): _message_rule(
        "service-contracts.amqplib-publish-symbol",
        "publish(exchange, routingKey, ...) or sendToQueue(queue, ...) (the "
        "default exchange keyed with the queue name) whose method the SCIP "
        "index resolves to an amqplib Channel or ConfirmChannel, on a "
        "receiver the file does not bind itself, names this exchange and "
        "routing key." + _TYPED + _SAME_NAME,
    ),
    ("amqplib", "consume", "symbol"): _message_rule(
        "service-contracts.amqplib-consume-symbol",
        "consume(queue, ...) whose method the SCIP index resolves to an "
        "amqplib Channel or ConfirmChannel, on a receiver the file does not "
        "bind itself, consumes a queue that receives this destination: the "
        "default exchange keyed with the queue name, or a bindQueue of that "
        "queue in the same file." + _TYPED + _SAME_NAME,
    ),
    ("ioredis", "publish", "access-path"): _message_rule(
        "service-contracts.ioredis-publish-access-path",
        "publish(channel, ...) or spublish on an ioredis Redis or Cluster client, or a client "
        "derived from it (duplicate()), names this channel."
        + _ACCESS_PATH
        + _SAME_NAME,
    ),
    ("ioredis", "consume", "access-path"): _message_rule(
        "service-contracts.ioredis-subscribe-access-path",
        "subscribe(channel, ...) or ssubscribe on an ioredis Redis or Cluster client, or a client "
        "derived from it (duplicate()), names this channel."
        + _ACCESS_PATH
        + _SAME_NAME,
    ),
    ("node-redis", "publish", "access-path"): _message_rule(
        "service-contracts.node-redis-publish-access-path",
        "publish(channel, ...) or spublish on a node-redis createClient() client, or a client "
        "derived from it (duplicate()), names this channel."
        + _ACCESS_PATH
        + _SAME_NAME,
    ),
    ("node-redis", "consume", "access-path"): _message_rule(
        "service-contracts.node-redis-subscribe-access-path",
        "subscribe(channel, ...) or ssubscribe on a node-redis createClient() client, or a client "
        "derived from it (duplicate()), names this channel."
        + _ACCESS_PATH
        + _SAME_NAME,
    ),
    ("stompjs", "publish", "access-path"): _message_rule(
        "service-contracts.stompjs-send-access-path",
        "publish({destination}) or send(destination, ...) on a @stomp/stompjs "
        "Client, or on a client from Stomp.over/Stomp.client (stompjs, "
        "@stomp/stompjs, webstomp-client), names this destination."
        + _ACCESS_PATH
        + _SAME_NAME,
    ),
    ("stompjs", "consume", "access-path"): _message_rule(
        "service-contracts.stompjs-subscribe-access-path",
        "subscribe(destination, ...) on a @stomp/stompjs Client, or on a client "
        "from Stomp.over/Stomp.client (stompjs, @stomp/stompjs, "
        "webstomp-client), names this destination." + _ACCESS_PATH + _SAME_NAME,
    ),
    ("rx-stomp", "publish", "access-path"): _message_rule(
        "service-contracts.rx-stomp-publish-access-path",
        "publish({destination}) on a @stomp/rx-stomp RxStomp names this "
        "destination." + _ACCESS_PATH + _SAME_NAME,
    ),
    ("rx-stomp", "consume", "access-path"): _message_rule(
        "service-contracts.rx-stomp-watch-access-path",
        "watch(destination) or watch({destination}) on a @stomp/rx-stomp RxStomp "
        "names this destination." + _ACCESS_PATH + _SAME_NAME,
    ),
    ("go-amqp", "publish"): _message_rule(
        "service-contracts.go-amqp-publish",
        "Publish or PublishWithContext, a method go/types resolves to an amqp "
        "client package, names this exchange and routing key." + _SAME_NAME,
    ),
    ("go-amqp", "consume"): _message_rule(
        "service-contracts.go-amqp-consume",
        "Consume or ConsumeWithContext, a method go/types resolves to an amqp "
        "client package, consumes a queue that receives this destination: the "
        "default exchange keyed with the queue name, or a QueueBind of that "
        "queue in the same file." + _SAME_NAME,
    ),
    ("spring-stomp", "consume"): _message_rule(
        "service-contracts.spring-stomp-message-mapping",
        "A method carries @MessageMapping (org.springframework.messaging."
        "handler.annotation) with this literal path, joined with its class's "
        "@MessageMapping path, under each application destination prefix that "
        "its module's MessageBrokerRegistry sets (none when it sets none)."
        + _SAME_NAME,
    ),
    ("spring-stomp", "publish"): _message_rule(
        "service-contracts.spring-stomp-send",
        "A @MessageMapping method's @SendTo names this destination, a "
        "@SubscribeMapping method answers a subscription to it (under the "
        "application prefix), or convertAndSend on a name declared only as a "
        "Spring SimpMessagingTemplate or SimpMessageSendingOperations names it."
        + _SAME_NAME,
    ),
    ("stompjs", "publish"): _message_rule(
        "service-contracts.stompjs-send",
        "send(destination, ...) or publish({destination}) on a name that every "
        "declaration and assignment in the file binds to Stomp.over, "
        "Stomp.client, webstomp or a @stomp/stompjs Client (or the StompJs.Client "
        "browser global), or types as that Client, or on AngularJS ngStomp's "
        "$stomp, names this destination." + _SAME_NAME,
    ),
    ("stompjs", "consume"): _message_rule(
        "service-contracts.stompjs-subscribe",
        "subscribe(destination, ...) on a name that every declaration and "
        "assignment in the file binds to Stomp.over, Stomp.client, webstomp or "
        "a @stomp/stompjs Client (or the StompJs.Client browser global), or "
        "types as that Client, or on AngularJS ngStomp's $stomp, names this "
        "destination." + _SAME_NAME,
    ),
    ("rx-stomp", "publish"): _message_rule(
        "service-contracts.rx-stomp-publish",
        "publish({destination}) on a name that every declaration and "
        "assignment in the file binds to, or types as, a @stomp/rx-stomp "
        "RxStomp names this destination." + _SAME_NAME,
    ),
    ("rx-stomp", "consume"): _message_rule(
        "service-contracts.rx-stomp-watch",
        "watch(destination) or watch({destination}) on a name that every "
        "declaration and assignment in the file binds to, or types as, a "
        "@stomp/rx-stomp RxStomp names this destination." + _SAME_NAME,
    ),
    ("ng2-stomp-service", "publish"): _message_rule(
        "service-contracts.ng2-stomp-service-send",
        "send(destination, body) on a name that every declaration and "
        "assignment in the file binds to, or types as, an ng2-stomp-service "
        "StompService (an injected constructor parameter) names this "
        "destination." + _SAME_NAME,
    ),
    ("ng2-stomp-service", "consume"): _message_rule(
        "service-contracts.ng2-stomp-service-subscribe",
        "subscribe(destination, callback) on a name that every declaration and "
        "assignment in the file binds to, or types as, an ng2-stomp-service "
        "StompService names this destination." + _SAME_NAME,
    ),
    ("graphql-subscriptions", "publish"): _message_rule(
        "service-contracts.graphql-pubsub-publish",
        "publish(topic, ...) on a name that every assignment in the file binds "
        "to a graphql-subscriptions PubSub (or the PubSub re-exported by "
        "apollo-server, graphql-yoga or @nestjs/graphql) names this topic. An "
        "in-memory PubSub delivers only within its own instance, so the "
        "destination is the file, the name and the topic." + _SAME_NAME,
    ),
    ("graphql-subscriptions", "consume"): _message_rule(
        "service-contracts.graphql-pubsub-subscribe",
        "asyncIterator(topic), asyncIterableIterator(topic) or subscribe(topic, "
        "...) on a name that every assignment in the file binds to a "
        "graphql-subscriptions PubSub names this topic; an array names each "
        "topic. The destination is the file, the name and the topic." + _SAME_NAME,
    ),
    ("graphql-redis-subscriptions", "publish"): _message_rule(
        "service-contracts.graphql-redis-pubsub-publish",
        "publish(channel, ...) on a name that every assignment in the file "
        "binds to a graphql-redis-subscriptions RedisPubSub names this Redis "
        "channel." + _SAME_NAME,
    ),
    ("graphql-redis-subscriptions", "consume"): _message_rule(
        "service-contracts.graphql-redis-pubsub-subscribe",
        "asyncIterator(channel), asyncIterableIterator(channel) or "
        "subscribe(channel, ...) on a name that every assignment in the file "
        "binds to a graphql-redis-subscriptions RedisPubSub names this Redis "
        "channel; an array names each channel." + _SAME_NAME,
    ),
    ("ioredis", "publish"): _message_rule(
        "service-contracts.ioredis-publish",
        "The TypeScript checker resolves publish(channel, ...) (or spublish) "
        "to the method of ioredis's client, and fixes the strings its first "
        "argument holds by their literal types (a constant, a union of "
        "literals, a for-of over an array of them): this Redis channel." + _SAME_NAME,
    ),
    ("ioredis", "consume"): _message_rule(
        "service-contracts.ioredis-subscribe",
        "The TypeScript checker resolves subscribe(channel) (or ssubscribe) "
        "to the method of ioredis's client, and fixes the strings its first "
        "argument holds by their literal types: this Redis channel." + _SAME_NAME,
    ),
    ("node-redis", "publish"): _message_rule(
        "service-contracts.node-redis-publish",
        "The TypeScript checker resolves publish(channel, ...) to the method "
        "of node-redis's client (redis, @redis/client), and fixes the strings "
        "its first argument holds by their literal types: this Redis channel."
        + _SAME_NAME,
    ),
    ("node-redis", "consume"): _message_rule(
        "service-contracts.node-redis-subscribe",
        "The TypeScript checker resolves subscribe(channel, ...) to the method "
        "of node-redis's client (redis, @redis/client), and fixes the strings "
        "its first argument holds by their literal types: this Redis channel."
        + _SAME_NAME,
    ),
    **{
        (f"{client}-declared", role): _message_rule(
            f"service-contracts.{client}-{verb}-declared-client",
            f"{verb}(channel) on this.<field>, where the class declares the "
            f"field (or a constructor parameter property) with one type "
            f"imported by name from {client}'s package, and the strings its "
            "first argument holds are fixed by syntax (a constant, a for-of "
            "over an array of them): this Redis channel. The index named no "
            "method there." + _SAME_NAME,
        )
        for client in ("ioredis", "node-redis")
        for role, verb in (("publish", "publish"), ("consume", "subscribe"))
    },
    ("redis-list", "publish"): _message_rule(
        "service-contracts.redis-list-push",
        "The language's type facts resolve the call to a Redis client's "
        "list push (LPUSH, RPUSH, LPUSHX, RPUSHX; go-redis by go/types, "
        "ioredis and node-redis by scip-typescript, redis-py by "
        "scip-python), or to the push half of a move (LMOVE, BLMOVE, "
        "RPOPLPUSH, BRPOPLPUSH), and its key argument folds to this text: "
        "this list, used as a queue." + _SAME_NAME,
    ),
    **{
        (client, "publish"): _message_rule(
            f"service-contracts.{client.replace('.', '-')}-publish",
            "The language's type facts resolve the call to a NATS client's "
            "publish or request (nats.go Publish, PublishMsg with a Msg "
            "literal's Subject, PublishRequest, PublishAsync, Request; nats-py "
            "and nats.js publish and request by their SCIP index), and its "
            "subject folds to this text (variable whole tokens read as *)."
            + _SAME_NAME,
        )
        for client in ("nats.go", "nats-py", "nats.js")
    },
    **{
        (client, "consume"): _message_rule(
            f"service-contracts.{client.replace('.', '-')}-subscribe",
            "The language's type facts resolve the call to a NATS client's "
            "subscription (nats.go Subscribe, QueueSubscribe, ChanSubscribe, "
            "PullSubscribe and their Sync forms; nats-py subscribe and "
            "pull_subscribe; nats.js subscribe), and its subject folds to this "
            "text; a wildcard subject also consumes each published subject it "
            "matches." + _SAME_NAME,
        )
        for client in ("nats.go", "nats-py", "nats.js")
    },
    ("redis-stream", "publish"): _message_rule(
        "service-contracts.redis-stream-add",
        "The language's type facts resolve the call to a Redis client's "
        "stream append (XADD; go-redis by go/types with the key in "
        "XAddArgs.Stream, ioredis and node-redis by scip-typescript, "
        "redis-py by scip-python), and its key folds to this text: this "
        "stream, used as a queue." + _SAME_NAME,
    ),
    ("redis-stream", "consume"): _message_rule(
        "service-contracts.redis-stream-read",
        "The language's type facts resolve the call to a Redis client's "
        "stream read or consumer-group command (XREAD, XREADGROUP, XGROUP "
        "CREATE, XACK, XCLAIM, XAUTOCLAIM), and the stream key it names (the "
        "first half of the STREAMS keys and ids, a streams mapping's keys, "
        "or the key argument) folds to this text: this stream, used as a "
        "queue." + _SAME_NAME,
    ),
    ("redis-list", "consume"): _message_rule(
        "service-contracts.redis-list-pop",
        "The language's type facts resolve the call to a Redis client's "
        "list pop (LPOP, RPOP, BLPOP, BRPOP, or the source of LMOVE, BLMOVE, "
        "RPOPLPUSH, BRPOPLPUSH; go-redis by go/types, ioredis and node-redis "
        "by scip-typescript, redis-py by scip-python), and its key argument "
        "folds to this text: this list, used as a queue." + _SAME_NAME,
    ),
    ("temporal", "publish"): _message_rule(
        "service-contracts.temporal-task-queue-send",
        "go/types types a struct literal as Temporal's StartWorkflowOptions, "
        "ChildWorkflowOptions or ActivityOptions (go.temporal.io/sdk), or "
        "scip-python resolves a task_queue keyword to the parameter of a "
        "temporalio callable other than Worker, or scip-typescript resolves a "
        "taskQueue property to an @temporalio options type other than "
        "WorkerOptions, and the task queue folds to this text: the workflow "
        "or activity is put on this task queue." + _SAME_NAME,
    ),
    ("temporal", "consume"): _message_rule(
        "service-contracts.temporal-worker",
        "go/types resolves the call to Temporal's worker.New "
        "(go.temporal.io/sdk/worker), scip-python resolves its task_queue "
        "keyword to the parameter of temporalio's Worker, or scip-typescript "
        "resolves a taskQueue property to @temporalio/worker's WorkerOptions, "
        "and the task queue folds to this text: the worker polls this task "
        "queue." + _SAME_NAME,
    ),
    ("pg-boss", "publish"): _message_rule(
        "service-contracts.pg-boss-send",
        "scip-typescript resolves the call to pg-boss's send, sendAfter, "
        "sendThrottled, sendDebounced or schedule (or a property to the name "
        "of a job given to insert), and the queue name folds to this text: "
        "jobs are put on this queue." + _SAME_NAME,
    ),
    ("pg-boss", "consume"): _message_rule(
        "service-contracts.pg-boss-work",
        "scip-typescript resolves the call to pg-boss's work or fetch, and the "
        "queue name folds to this text: this code runs the queue's jobs." + _SAME_NAME,
    ),
    ("graphile-worker", "publish"): _message_rule(
        "service-contracts.graphile-worker-add-job",
        "scip-typescript resolves the call to graphile-worker's addJob or "
        "quickAddJob, or a SQL string calls graphile_worker.add_job, and the "
        "task identifier (written, or the value bound to its parameter) "
        "folds to this text: a job of this task is added." + _SAME_NAME,
    ),
    ("graphile-worker", "consume"): _message_rule(
        "service-contracts.graphile-worker-task",
        "scip-typescript resolves a property to graphile-worker's "
        "RunnerOptions taskList, and this text is one of its keys: the "
        "runner runs this task." + _SAME_NAME,
    ),
    ("agenda", "publish"): _message_rule(
        "service-contracts.agenda-schedule",
        "scip-typescript resolves the call to Agenda's now, create, every or "
        "schedule, and the job name folds to this text: a job of this name "
        "is scheduled." + _SAME_NAME,
    ),
    ("agenda", "consume"): _message_rule(
        "service-contracts.agenda-define",
        "scip-typescript resolves the call to Agenda's define, and the job "
        "name folds to this text: this code runs the jobs of this name." + _SAME_NAME,
    ),
    ("inngest", "publish"): _message_rule(
        "service-contracts.inngest-send",
        "scip-typescript resolves the call to the Inngest client's send, or "
        "it is a sendEvent of the step tools an Inngest function's handler "
        "is given, and an event payload's name folds to this text: the "
        "event is sent." + _SAME_NAME,
    ),
    ("inngest", "consume"): _message_rule(
        "service-contracts.inngest-function",
        "scip-typescript resolves the call to the Inngest client's "
        "createFunction and a trigger's event folds to this text, or it is "
        "a waitForEvent of the step tools that function's handler is given: "
        "the function runs on, or waits for, this event." + _SAME_NAME,
    ),
    ("redux", "publish"): _message_rule(
        "service-contracts.redux-action",
        "An object literal's type property, in a package that depends on "
        "redux or @reduxjs/toolkit, folds to this text or scip-typescript "
        "resolves it to this declaration, and a reducer's case or === on an "
        "action's type names the same: an action of this type is created "
        "for the store's reducers." + _SAME_NAME,
    ),
    ("redux", "consume"): _message_rule(
        "service-contracts.redux-reducer-case",
        "A case under switch (<x>.type), or <x>.type === K, in a package that "
        "depends on redux or @reduxjs/toolkit, names this type (folded text "
        "or the declaration scip-typescript resolves it to), and an action "
        "object literal names the same: this code handles the action." + _SAME_NAME,
    ),
    ("eventemitter2", "publish"): _message_rule(
        "service-contracts.eventemitter2-emit",
        "scip-typescript resolves the call to EventEmitter2's emit or "
        "emitAsync (the emitter NestJS's event-emitter module injects), and "
        "the event name folds to this text: the event is emitted in the "
        "process." + _SAME_NAME,
    ),
    ("eventemitter2", "consume"): _message_rule(
        "service-contracts.eventemitter2-listener",
        "scip-typescript resolves the call to an EventEmitter2 listener "
        "method (on, once, many, addListener and their prepend forms) or a "
        "method decorator to @nestjs/event-emitter's OnEvent, and the event "
        "name folds to this text: the listener runs on this event." + _SAME_NAME,
    ),
    ("socket.io", "publish"): _message_rule(
        "service-contracts.socket-io-emit",
        "scip-typescript resolves the call to a Socket.IO server's or "
        "client's emit, emitWithAck or serverSideEmit, or scip-python to "
        "python-socketio's or Flask-SocketIO's emit, call or send, and the "
        "event name "
        "folds to this text: the other side's listeners of this event run."
        + _SAME_NAME,
    ),
    ("socket.io", "consume"): _message_rule(
        "service-contracts.socket-io-listener",
        "scip-typescript resolves the call to a Socket.IO server's or "
        "client's on or once, or scip-python a function's decorator to "
        "python-socketio's or Flask-SocketIO's on or event (an on_<event> "
        "method of a Namespace class), and the event name folds to this "
        "text: the "
        "listener runs when the other side emits this event." + _SAME_NAME,
    ),
    ("django-signal", "publish"): _message_rule(
        "service-contracts.django-signal-send",
        "scip-python resolves the call to django.dispatch's Signal.send (or "
        "send_robust, asend, asend_robust) on a signal bound to a name, and "
        "this text is that name's dotted path: the signal is sent in the "
        "process." + _SAME_NAME,
    ),
    ("django-signal", "consume"): _message_rule(
        "service-contracts.django-signal-receiver",
        "scip-python resolves the call to django.dispatch's Signal.connect, "
        "or a function's decorator to django.dispatch's receiver, on a "
        "signal bound to a name whose dotted path is this text: the "
        "receiver runs when it is sent." + _SAME_NAME,
    ),
    ("blinker", "publish"): _message_rule(
        "service-contracts.blinker-send",
        "scip-python resolves the call to blinker's Signal.send (or "
        "send_async) on a signal bound to a name, and this text is that "
        "name's dotted path: the signal is sent in the process." + _SAME_NAME,
    ),
    ("blinker", "consume"): _message_rule(
        "service-contracts.blinker-connect",
        "scip-python resolves the call or decorator to blinker's "
        "Signal.connect on a signal bound to a name whose dotted path is this "
        "text: the receiver runs when it is sent." + _SAME_NAME,
    ),
    ("asynq", "publish"): _message_rule(
        "service-contracts.asynq-new-task",
        "go/types resolves the call to asynq.NewTask (or NewTaskWithHeaders) "
        "(github.com/hibiken/asynq), and the type argument folds to this "
        "text: a job of this type." + _SAME_NAME,
    ),
    ("river", "publish"): _message_rule(
        "service-contracts.river-insert",
        "go/types resolves the call to Insert (or InsertTx) of River's Client "
        "(github.com/riverqueue/river), or a literal of its InsertManyParams "
        "gives Args, and the job arguments' type has a Kind method returning "
        "this text: this job kind." + _SAME_NAME,
    ),
    ("river", "consume"): _message_rule(
        "service-contracts.river-worker",
        "go/types resolves the call to River's AddWorker (or AddWorkerSafely), "
        "and its job arguments type argument has a Kind method returning "
        "this text: the worker runs the jobs of this kind." + _SAME_NAME,
    ),
    ("asynq", "consume"): _message_rule(
        "service-contracts.asynq-handle",
        "go/types resolves the call to HandleFunc or Handle of asynq's "
        "ServeMux, and the pattern argument folds to this text: the handler "
        "of jobs of this type (matched exactly)." + _SAME_NAME,
    ),
    ("watermill", "publish"): _message_rule(
        "service-contracts.watermill-publish",
        "go/types resolves the call to Publish(topic, messages...) of a "
        "Watermill Pub/Sub (message.Publisher or a type of a Watermill "
        "module), or to a message.Router handler's publish topic "
        "(AddHandler), and the topic folds to this text: this Watermill "
        "topic." + _SAME_NAME,
    ),
    ("watermill", "consume"): _message_rule(
        "service-contracts.watermill-subscribe",
        "go/types resolves the call to Subscribe(ctx, topic) of a Watermill "
        "Pub/Sub, or to a message.Router handler's subscribe topic "
        "(AddHandler, AddNoPublisherHandler, AddConsumerHandler), and the "
        "topic folds to this text: this Watermill topic." + _SAME_NAME,
    ),
    ("dapr", "publish"): _message_rule(
        "service-contracts.dapr-publish",
        "A Dapr SDK publishes to a pub/sub component and topic that fold to "
        "this text: Python publish_event(s) on a name bound to DaprClient, "
        "JavaScript pubsub.publish on a name bound to new DaprClient from "
        "@dapr/dapr, or a Go call go/types resolves to PublishEvent(s) of "
        "the go-sdk client. The destination is component/topic." + _SAME_NAME,
    ),
    ("dapr", "consume"): _message_rule(
        "service-contracts.dapr-subscribe",
        "A Dapr SDK subscribes to a pub/sub component and topic that fold to "
        "this text: Python @app.subscribe on the gRPC App or the FastAPI or "
        "Flask DaprApp, or subscribe(_with_handler) on a DaprClient; "
        "JavaScript pubsub.subscribe (and its variants) on a DaprServer or "
        "DaprClient from @dapr/dapr; a Go common.Subscription or "
        "SubscriptionOptions literal of the go-sdk. The destination is "
        "component/topic." + _SAME_NAME,
    ),
    ("machinery", "publish"): _message_rule(
        "service-contracts.machinery-signature",
        "go/types gives a composite literal the type tasks.Signature of "
        "machinery (v1 or v2), and its Name folds to this text: a task of "
        "this name, sent." + _SAME_NAME,
    ),
    ("machinery", "consume"): _message_rule(
        "service-contracts.machinery-register-task",
        "go/types resolves the call to machinery's Server.RegisterTask(name, "
        "function), and the name folds to this text: the function the worker "
        "runs for this task." + _SAME_NAME,
    ),
    **{
        (broker, role): _message_rule(
            f"service-contracts.{broker}-{verb}",
            f"The file imports {broker}'s API (or NestJS's module for it), and "
            f"{how}, whose queue name folds to this text: this job queue." + _SAME_NAME,
        )
        for broker in ("bull", "bullmq")
        for role, verb, how in (
            (
                "publish",
                "add",
                "add or addBulk is called on a Queue constructed in the file "
                "or a field injected with @InjectQueue(name)",
            ),
            (
                "consume",
                "process",
                "a Worker is constructed, a class is decorated "
                "@Processor(name), or a Bull Queue's process is called",
            ),
        )
    },
    **{
        (library, "publish"): _message_rule(
            f"service-contracts.{library}-enqueue",
            f"scip-python resolves the call to {library}'s enqueue API "
            f"({enqueue}) on a job, or on a function or name it is given, and "
            "the job's name is this text: this background job." + _SAME_NAME,
        )
        for library, enqueue in (
            ("celery", "delay, apply_async, s, si, signature, send_task"),
            ("rq", "delay, Queue.enqueue, enqueue_call, enqueue_in, enqueue_at"),
            ("dramatiq", "send, send_with_options"),
            ("arq", "ArqRedis.enqueue_job"),
            ("huey", "calling the task, schedule, s"),
            (
                "taskiq",
                "kiq, kicker, schedule_by_time, schedule_by_cron, AsyncKicker",
            ),
            ("procrastinate", "defer, defer_async, configure, App.configure_task"),
            ("saq", "Queue.enqueue, Queue.apply"),
            (
                "django-q",
                "async_task, schedule, async_iter, AsyncTask, a Schedule row's "
                "func, and their hook",
            ),
        )
    },
    **{
        (client, "publish"): _message_rule(
            f"service-contracts.{client}-publish",
            f"The language's type facts resolve the call to {api}'s publish, "
            "and its topic folds to this text (a variable whole level is +). "
            "Subscriptions whose filter matches the topic receive it." + _SAME_NAME,
        )
        for client, api in (
            ("paho-mqtt", "paho-mqtt Client"),
            ("aiomqtt", "aiomqtt Client"),
            ("fastapi-mqtt", "fastapi-mqtt FastMQTT"),
            ("mqtt.js", "MQTT.js MqttClient"),
            ("paho.mqtt.golang", "Eclipse Paho (Go) Client"),
            ("paho.golang", "paho.golang (a Publish packet literal)"),
        )
    },
    **{
        (client, "consume"): _message_rule(
            f"service-contracts.{client}-subscribe",
            f"The language's type facts resolve the call to {api}, whose topic "
            "filter folds to this text (a shared $share/<group>/ prefix "
            "removed). A filter with + or # also consumes each topic published "
            "in the graph that it matches." + _SAME_NAME,
        )
        for client, api in (
            ("paho-mqtt", "paho-mqtt Client.subscribe or message_callback_add"),
            ("aiomqtt", "aiomqtt Client.subscribe"),
            ("fastapi-mqtt", "fastapi-mqtt FastMQTT.subscribe"),
            ("mqtt.js", "MQTT.js MqttClient.subscribe"),
            ("paho.mqtt.golang", "Eclipse Paho (Go) Client.Subscribe or AddRoute"),
            ("paho.golang", "paho.golang (a SubscribeOptions literal)"),
        )
    },
    ("postgres-sql", "publish"): _message_rule(
        "service-contracts.postgres-notify",
        "SQL text the code passes to a call (folded from literals, constants, "
        "templates and the function's callers) is a NOTIFY statement on this "
        "channel, or calls pg_notify with it as a literal or as the value "
        "bound to its parameter: PostgreSQL delivers the notification to "
        "every session listening on the channel. Unquoted channel names "
        "fold to lower case." + _SAME_NAME,
    ),
    ("postgres-sql", "consume"): _message_rule(
        "service-contracts.postgres-listen",
        "SQL text the code passes to a call (folded from literals, constants, "
        "templates and the function's callers) is a LISTEN statement on this "
        "channel: the session receives its notifications. Unquoted channel "
        "names fold to lower case." + _SAME_NAME,
    ),
    ("postgres-sql-file", "publish"): _message_rule(
        "service-contracts.postgres-file-notify",
        "A statement of this SQL file (a trigger or function body, a "
        "migration) is NOTIFY on this channel or calls pg_notify with it as "
        "a literal." + _SAME_NAME,
    ),
    ("postgres-sql-file", "consume"): _message_rule(
        "service-contracts.postgres-file-listen",
        "A statement of this SQL file is LISTEN on this channel." + _SAME_NAME,
    ),
    ("pgxlisten", "consume"): _message_rule(
        "service-contracts.pgxlisten-handler",
        "go/types resolves the call to pgxlisten's Listener.Handle, whose "
        "first argument is this channel: the listener LISTENs on it and runs "
        "the handler for each notification." + _SAME_NAME,
    ),
    ("asyncpg", "consume"): _message_rule(
        "service-contracts.asyncpg-listener",
        "scip-python resolves the call to asyncpg's Connection.add_listener, "
        "whose first argument is this channel: asyncpg LISTENs on it and runs "
        "the callback for each notification." + _SAME_NAME,
    ),
    ("celery-beat", "publish"): _message_rule(
        "service-contracts.celery-beat-schedule",
        "An entry of Celery's beat_schedule setting (beat_schedule, "
        "CELERYBEAT_SCHEDULE or <NAMESPACE>_BEAT_SCHEDULE for the namespace "
        "given to config_from_object, or the app's conf.beat_schedule) names "
        "this text as its task: Celery beat enqueues this background job on "
        "its schedule." + _SAME_NAME,
    ),
    **{
        (library, "consume"): _message_rule(
            f"service-contracts.{library}-job",
            f"scip-python resolves the function's decorator to {library}'s "
            f"job declaration ({declares}), or the function is given to "
            f"{library} to enqueue, and its job name ({named}) is this text: "
            "the worker runs this function for this background job." + _SAME_NAME,
        )
        for library, declares, named in (
            (
                "celery",
                "@app.task, @shared_task",
                "the name keyword, else <module>.<function>",
            ),
            (
                "rq",
                "@job, or Queue.enqueue(f) or its dotted name",
                "<module>.<function>",
            ),
            ("dramatiq", "@actor", "the actor_name keyword, else the function's name"),
            (
                "arq",
                "func(f), or the functions list of a Worker or of a worker "
                "settings class that references arq",
                "func's name keyword, else the function's name",
            ),
            (
                "huey",
                "@huey.task, @huey.periodic_task, @huey.context_task, djhuey's",
                "<module>.<the name keyword, else the function's name>",
            ),
            (
                "taskiq",
                "@broker.task, broker.register_task(f)",
                "the first argument or task_name keyword, else <module>:<function>",
            ),
            (
                "procrastinate",
                "@app.task, a blueprint's @task",
                "the name keyword, else <module>.<function>",
            ),
            (
                "saq",
                "the functions of a Worker or of a settings dictionary in a "
                "file that references saq",
                "the name of a (name, function) pair, else the function's name",
            ),
            (
                "django-q",
                "the function, or its dotted name, is given to Django-Q to enqueue",
                "<module>.<function>",
            ),
        )
    },
    ("go-redis", "publish"): _message_rule(
        "service-contracts.go-redis-publish",
        "go/types resolves Publish(ctx, channel, message) (or SPublish) to "
        "the method of go-redis's client, and the channel argument folds to "
        "this text: this Redis channel." + _SAME_NAME,
    ),
    ("go-redis", "consume"): _message_rule(
        "service-contracts.go-redis-subscribe",
        "go/types resolves Subscribe(ctx, channel) (or SSubscribe) to the "
        "method of go-redis's client, and the channel argument folds to this "
        "text: this Redis channel." + _SAME_NAME,
    ),
    ("spring-cloud-stream", "publish"): _message_rule(
        "service-contracts.spring-cloud-stream-output",
        "Code sends to a Spring Cloud Stream binding (Source.output(), @SendTo "
        "or StreamBridge.send) in a service that runs it (its own module, or a "
        "module whose pom.xml depends on it), and that service binds the "
        "binding to this destination by spring.cloud.stream.bindings.<name>."
        "destination, or by the binding's name, through its Kafka or RabbitMQ "
        "binder." + _SAME_NAME,
    ),
    ("spring-cloud-stream", "consume"): _message_rule(
        "service-contracts.spring-cloud-stream-listener",
        "A @StreamListener method listens on a Spring Cloud Stream binding in a "
        "service that runs it, and that service binds the binding to this "
        "destination by spring.cloud.stream.bindings.<name>.destination, or by "
        "the binding's name, through its Kafka or RabbitMQ binder." + _SAME_NAME,
    ),
    ("spring-cloud-function", "publish"): _message_rule(
        "service-contracts.spring-cloud-function-output",
        "A Supplier or Function @Bean (java.util.function) in a service that runs "
        "it is bound by Spring Cloud Stream: the service's "
        "spring.cloud.function.definition lists it, or it is the service's only "
        "functional bean. Its <bean>-out-0 binding (or the name "
        "spring.cloud.stream.function.bindings gives it) is bound to this "
        "destination by spring.cloud.stream.bindings.<name>.destination, or by "
        "the binding's name, through its Kafka or RabbitMQ binder." + _SAME_NAME,
    ),
    ("spring-cloud-function", "consume"): _message_rule(
        "service-contracts.spring-cloud-function-input",
        "A Consumer or Function @Bean (java.util.function) in a service that runs "
        "it is bound by Spring Cloud Stream: the service's "
        "spring.cloud.function.definition lists it, or it is the service's only "
        "functional bean. Its <bean>-in-0 binding (or the name "
        "spring.cloud.stream.function.bindings gives it) is bound to this "
        "destination by spring.cloud.stream.bindings.<name>.destination, or by "
        "the binding's name, through its Kafka or RabbitMQ binder." + _SAME_NAME,
    ),
}

REQUEST_RULES = {
    contract_rules.HTTP_SERVICE_PATH: register_rule(
        EvidenceRule(
            contract_rules.HTTP_SERVICE_PATH,
            "pattern_matched",
            "The request names a service (a Feign client's name, or the URL's "
            "literal host) equal to exactly one service's spring.application.name "
            "or deployment name, or to a host name that only that service's "
            "deployments answer to (a Compose service name, or a Kubernetes "
            "Service selecting its workload), and its method and path fit this "
            "route of that service more "
            "specifically than any other; the value of unknown URL parts is not "
            "traced.",
        )
    ),
    contract_rules.HTTP_PATH: register_rule(
        EvidenceRule(
            contract_rules.HTTP_PATH,
            "pattern_matched",
            "The request names no known service, and its method and path fit "
            "this route more specifically than any other route in the "
            "repository; the host, base URL and gateway are not checked.",
        )
    ),
    contract_rules.HTTP_UNKNOWN_BASE: register_rule(
        EvidenceRule(
            contract_rules.HTTP_UNKNOWN_BASE,
            "pattern_matched",
            "The request fits no route by its whole path, and this route is "
            "declared under a base the source does not fix (a prefix read from "
            "settings or a variable, so its path is stored without it). The "
            "request's path, after one or more leading literal segments that "
            "stand for that base, fits this route, and no other such route fits.",
        )
    ),
    contract_rules.HTTP_REQUEST_BASE: register_rule(
        EvidenceRule(
            contract_rules.HTTP_REQUEST_BASE,
            "pattern_matched",
            "The request's own base is not fixed by the source (a URL read "
            "from settings or a variable) and its path fits no route whole. "
            "After one or more leading literal segments, which stand for the "
            "path that base adds, this route's path fits the request's, and no "
            "other route fits with as few segments skipped.",
        )
    ),
    contract_rules.HTTP_LOCAL_PORT: register_rule(
        EvidenceRule(
            contract_rules.HTTP_LOCAL_PORT,
            "pattern_matched",
            "The request's literal host is a loopback name (localhost, "
            "127.0.0.1) with a literal port that a program of the repository "
            "is configured to listen on (a Kratos configs/*.yaml "
            "server.http.addr), and its method and path fit this route, "
            "served from that program's directory (its own file, or a Go file "
            "of the program registering the generated HTTP handlers of a "
            "google.api.http route), more specifically than any other route "
            "that program serves.",
        )
    ),
    contract_rules.HTTP_GATEWAY: register_rule(
        EvidenceRule(
            contract_rules.HTTP_GATEWAY,
            "pattern_matched",
            "The request has no literal host and names no known service, its "
            "path starts with the literal prefix of a gateway route (a Spring "
            "Cloud Gateway Path predicate or an nginx location with "
            "proxy_pass), and, with that prefix replaced as the route "
            "declares, its method and path fit this route of the route's "
            "target service (or of any service, when the target is not a "
            "known service name) more specifically than any other.",
        )
    ),
    contract_rules.HTTP_STATIC_ORIGIN: register_rule(
        EvidenceRule(
            contract_rules.HTTP_STATIC_ORIGIN,
            "pattern_matched",
            "The request has no host and is sent from a file in a folder a "
            "server of the repository serves as static files (express.static, "
            "serve-static, koa-static, Starlette/FastAPI StaticFiles, Flask's "
            "static folder, Go's http.FileServer(http.Dir)), so a browser "
            "sends it to the origin that served the page: its method and path "
            "fit this route of that server's project more specifically than "
            "any other route of it (or a gateway route that project declares "
            "forwards it).",
        )
    ),
}
_LOCUST_HOST = (
    "A Locust request written without a host takes the --host (or -H) of "
    "the locust command line that every deployment running its file runs "
    "(a Kubernetes container's command and args, else the ENTRYPOINT and "
    "CMD of the Dockerfile in its build context), with ${VAR} replaced by "
    "the literal value that deployment sets; all of them give one host. "
)
LOCUST_HOST_RULES = {
    rule: register_rule(
        EvidenceRule(
            f"service-contracts.locust-host-{rule.rpartition('.http-')[2]}",
            "pattern_matched",
            _LOCUST_HOST + REQUEST_RULES[rule].description,
        )
    )
    for rule in REQUEST_RULES
}
# A destination passed to the function around the site by its callers.
ARGUMENT_RULE = _message_rule(
    "service-contracts.destination-argument",
    "The site's destination is built from parameters of the module-level "
    "function around it, which nothing in the function assigns again, and "
    "a call of that function (in its own module, or in a module importing it "
    "by name or as a namespace through a relative path or tsconfig paths "
    "alias) gives this value with its arguments, folded in the calling "
    "module, in place of the parameters. A member the site's class reads but "
    "leaves to its subclasses (abstract, declared without a value, or never "
    "assigned in the class) takes the value each concrete subclass the index "
    "resolves gives it by a field initializer or class-body assignment. The "
    "site itself is read by the rule in site_rule; argument_from lists the "
    "calls or subclasses." + _SAME_NAME,
)
_OAPI_CODEGEN = (
    "oapi-codegen, run by a //go:generate directive of the repository with "
    "client among the kinds it generates, made this request builder "
    "(New<Operation>Request) for an operation of the spec the directive "
    "names; the generated file declares it. The method and path are the "
    "operation's, under the server URL the client is given at run time, "
    "which is not read. "
)
OAPI_CODEGEN_REQUEST_RULES = {
    rule: register_rule(
        EvidenceRule(
            f"service-contracts.oapi-codegen-client-{rule.rpartition('.http-')[2]}",
            "pattern_matched",
            _OAPI_CODEGEN + REQUEST_RULES[rule].description,
        )
    )
    for rule in REQUEST_RULES
}
_ORVAL = (
    "orval generated this file from an OpenAPI spec (its header says so) and "
    "sends the operation through the configured mutator, called with the "
    "request config orval builds ({url, method, ...}); the path is the one "
    "orval wrote, under the base URL the mutator adds at run time, which is "
    "not read. "
)
ORVAL_REQUEST_RULES = {
    rule: register_rule(
        EvidenceRule(
            f"service-contracts.orval-client-{rule.rpartition('.http-')[2]}",
            "pattern_matched",
            _ORVAL + REQUEST_RULES[rule].description,
        )
    )
    for rule in REQUEST_RULES
}
_HEY_API = (
    "@hey-api/openapi-ts generated this file from an OpenAPI spec (its "
    "header says so) and sends the operation through its client: "
    "client.<method>({url, ...}), the method named by the call, or "
    "__request(OpenAPI, {method, url, ...}) in its legacy clients. The path "
    "is the one it wrote, each {parameter} filled in at run time, under the "
    "base URL the client is configured with at run time, which is not read. "
)
HEY_API_REQUEST_RULES = {
    rule: register_rule(
        EvidenceRule(
            f"service-contracts.hey-api-client-{rule.rpartition('.http-')[2]}",
            "pattern_matched",
            _HEY_API + REQUEST_RULES[rule].description,
        )
    )
    for rule in REQUEST_RULES
}
_OPENAPI_SPEC = (
    "A string literal of the file is the path template of an operation of "
    "an OpenAPI document the repository keeps, in a function that also "
    "writes one of that path's HTTP methods as a string literal: the code a "
    "generator wrote from the document to send the operation, whichever "
    "generator and style. The path is the document's, each {parameter} "
    "filled in at run time, under a base URL set at run time, which is not "
    "read. "
)
OPENAPI_SPEC_REQUEST_RULES = {
    rule: register_rule(
        EvidenceRule(
            f"service-contracts.openapi-spec-client-{rule.rpartition('.http-')[2]}",
            "pattern_matched",
            _OPENAPI_SPEC + REQUEST_RULES[rule].description,
        )
    )
    for rule in REQUEST_RULES
}
# How the service that runs a module is named (SpringConfig.identity).
IDENTITY_RULES = {
    "spring-application-name": register_rule(
        EvidenceRule(
            "service-contracts.service-spring-application-name",
            "pattern_matched",
            "The module's spring.application.name names the service; without "
            "one, the SPRING_APPLICATION_NAME, or the spring.application.name "
            "under the active profiles in the SPRING_CONFIG_LOCATION files, "
            "that every Compose service building the module gives it.",
        )
    ),
    "compose-service": register_rule(
        EvidenceRule(
            "service-contracts.service-compose-name",
            "pattern_matched",
            "The module sets no spring.application.name, and every Compose "
            "service whose build context is the module's directory has this "
            "name.",
        )
    ),
    "module-name": register_rule(
        EvidenceRule(
            "service-contracts.service-module-name",
            "pattern_matched",
            "Compose services with different names build the module and none "
            "names it: the service is named after the module's directory.",
        )
    ),
}
_OPENAPI_CLIENT = (
    "A call of a method of a Java API class that an "
    "openapi-generator execution (generator java, version 4 or later) of the "
    "Maven plugin in a pom.xml or the Gradle plugin in a build.gradle(.kts) "
    "of the repository makes from a spec sends that "
    "operation: on a name declared once in the file with that class as its "
    "type, or on a new instance. The method and path are the operation's, "
    "under the spec's first server URL, or under an unknown base when the "
    "module calls setBasePath, setServers or setServerIndex. "
)
OPENAPI_REQUEST_RULES = {
    contract_rules.HTTP_SERVICE_PATH: register_rule(
        EvidenceRule(
            "service-contracts.openapi-client-service-path",
            "pattern_matched",
            _OPENAPI_CLIENT
            + "The server URL's literal host equals exactly one service's "
            "spring.application.name, and the request fits this route of that "
            "service more specifically than any other.",
        )
    ),
    contract_rules.HTTP_PATH: register_rule(
        EvidenceRule(
            "service-contracts.openapi-client-path",
            "pattern_matched",
            _OPENAPI_CLIENT
            + "The host names no known service, and the request fits this "
            "route more specifically than any other route in the repository; "
            "the host and port are not checked.",
        )
    ),
    contract_rules.HTTP_LOCAL_PORT: register_rule(
        EvidenceRule(
            "service-contracts.openapi-client-local-port",
            "pattern_matched",
            _OPENAPI_CLIENT
            + "The request's literal host is a loopback name (localhost, "
            "127.0.0.1) with a literal port that a program of the repository "
            "is configured to listen on (a Kratos configs/*.yaml "
            "server.http.addr), and its method and path fit this route, "
            "served from that program's directory (its own file, or a Go file "
            "of the program registering the generated HTTP handlers of a "
            "google.api.http route), more specifically than any other route "
            "that program serves.",
        )
    ),
    contract_rules.HTTP_UNKNOWN_BASE: register_rule(
        EvidenceRule(
            "service-contracts.openapi-client-path-unknown-base",
            "pattern_matched",
            _OPENAPI_CLIENT
            + "The request fits no route by its whole path, and this route is "
            "declared under a base the source does not fix (a prefix read from "
            "settings or a variable, so its path is stored without it). The "
            "request's path, after one or more leading literal segments that "
            "stand for that base, fits this route, and no other such route fits.",
        )
    ),
    contract_rules.HTTP_REQUEST_BASE: register_rule(
        EvidenceRule(
            "service-contracts.openapi-client-path-request-base",
            "pattern_matched",
            _OPENAPI_CLIENT
            + "The request's own base is not fixed by the source (a URL read "
            "from settings or a variable) and its path fits no route whole. "
            "After one or more leading literal segments, which stand for the "
            "path that base adds, this route's path fits the request's, and no "
            "other route fits with as few segments skipped.",
        )
    ),
    contract_rules.HTTP_GATEWAY: register_rule(
        EvidenceRule(
            "service-contracts.openapi-client-gateway",
            "pattern_matched",
            _OPENAPI_CLIENT
            + "With an unknown base, the path starts with the literal prefix "
            "of a gateway route and, with that prefix replaced, fits this "
            "route of the route's target service more specifically than any "
            "other.",
        )
    ),
}
_OPENAPI_FEIGN = (
    "A call of a method of a Feign client <Api>Client that an "
    "openapi-generator execution (generator spring, library spring-cloud, "
    "version 7 or later, interfaceOnly false) in the repository makes from a "
    "spec sends that operation: on a name declared once in the file with that "
    "class as its type. The method and path are the operation's, under the "
    "client's base, which is a property or service discovery and so is not "
    "fixed. "
)
OPENAPI_FEIGN_REQUEST_RULES = {
    contract_rules.HTTP_PATH: register_rule(
        EvidenceRule(
            "service-contracts.openapi-feign-client-path",
            "pattern_matched",
            _OPENAPI_FEIGN
            + "The request fits this route more specifically than any other "
            "route in the repository.",
        )
    ),
    contract_rules.HTTP_UNKNOWN_BASE: register_rule(
        EvidenceRule(
            "service-contracts.openapi-feign-client-path-unknown-base",
            "pattern_matched",
            _OPENAPI_FEIGN
            + "The request fits no route by its whole path, and this route is "
            "declared under a base the source does not fix (a prefix read from "
            "settings or a variable, so its path is stored without it). The "
            "request's path, after one or more leading literal segments that "
            "stand for that base, fits this route, and no other such route fits.",
        )
    ),
    contract_rules.HTTP_REQUEST_BASE: register_rule(
        EvidenceRule(
            "service-contracts.openapi-feign-client-path-request-base",
            "pattern_matched",
            _OPENAPI_FEIGN
            + "The request's own base is not fixed by the source (a URL read "
            "from settings or a variable) and its path fits no route whole. "
            "After one or more leading literal segments, which stand for the "
            "path that base adds, this route's path fits the request's, and no "
            "other route fits with as few segments skipped.",
        )
    ),
    contract_rules.HTTP_GATEWAY: register_rule(
        EvidenceRule(
            "service-contracts.openapi-feign-client-gateway",
            "pattern_matched",
            _OPENAPI_FEIGN
            + "The path starts with the literal prefix of a gateway route and, "
            "with that prefix replaced, fits this route of the route's target "
            "service more specifically than any other.",
        )
    ),
}
GRPC_SERVER_RULES = {
    rule_id: register_rule(EvidenceRule(rule_id, "pattern_matched", description))
    for rule_id, description in (
        (
            grpc_contracts.GO_REGISTER,
            "pb.RegisterXServer(server, impl) registers a value of type T "
            "(&T{}, new(T), or a name bound once to one of those) for service X, "
            "and T declares, in the same Go package directory, a method named "
            "as this rpc.",
        ),
        (
            grpc_contracts.GO_REGISTER_CONSTRUCTOR,
            "pb.RegisterXServer(server, f(...)) registers the value of f, a "
            "function of the same Go package directory (declared in one file "
            "only) whose only result is T or *T for a struct type T of that "
            "package, for service X; T declares, in that directory, a method "
            "named as this rpc.",
        ),
        (
            grpc_contracts.PYTHON_SERVICER,
            "A class inheriting XServicer (or a class of the same file "
            "inheriting such a class) defines a method named as this rpc of "
            "service X.",
        ),
        (
            grpc_contracts.JAVA_IMPL_BASE,
            "A class extending XGrpc.XImplBase declares a method named as this "
            "rpc of service X with a lowercase first letter.",
        ),
        (
            grpc_contracts.CSHARP_SERVICE_BASE,
            "A C# class deriving from X.XBase (the base class Grpc.Tools "
            "generates inside the static class X), or a class of the same "
            "file deriving from such a class, declares a method named as this "
            "rpc of service X.",
        ),
        (
            grpc_contracts.NODE_ADD_SERVICE,
            "server.addService(pkg.X.service, {key: handler}) maps the rpc "
            "named by key to a function or method declared in the same file.",
        ),
        (
            grpc_contracts.NODE_STATIC_ADD_SERVICE,
            "server.addService(m.XService, {key: handler}), where m is a "
            "grpc-tools *_grpc_pb module (or XService is imported from one), "
            "maps the rpc named by key to a function or method declared in the "
            "same file.",
        ),
    )
}
GRPC_SERVER_RULES[grpc_contracts.CONNECT_TS_IMPL] = register_rule(
    EvidenceRule(
        grpc_contracts.CONNECT_TS_IMPL,
        "pattern_matched",
        "A TypeScript class declared to implement service X, as "
        "ServiceImpl<typeof X> (what a Connect router's router.service(X, impl) "
        "takes; Partial<...> too) or ts-proto's XServiceImplementation (what "
        "nice-grpc's server.add takes), with X the generated descriptor followed "
        "through imports as for Connect clients; the class's method named as an "
        "rpc of X (lowerCamel) serves it. Test files (.spec, .test, __tests__) "
        "are not read. Where the class is registered is not checked.",
    )
)
GRPC_SERVER_RULES[grpc_contracts.GRPC_JS_SERVER] = register_rule(
    EvidenceRule(
        grpc_contracts.GRPC_JS_SERVER,
        "pattern_matched",
        "A TypeScript class declared to implement an imported grpc-js server "
        "interface IXServer (grpc-tools' typings) or XServer (ts-proto's "
        "grpc-js output), with X a service of the repository's protos (one "
        "package); the class's method named as an rpc of X (lowerCamel) "
        "serves it, as server.addService(XService, impl) takes it. Test files "
        "are not read; where the class is registered is not checked.",
    )
)
GRPC_SERVER_RULES[grpc_contracts.NEST_METHOD] = register_rule(
    EvidenceRule(
        grpc_contracts.NEST_METHOD,
        "pattern_matched",
        "A TypeScript class method decorated @GrpcMethod(service?, rpc?) "
        "(or @GrpcStreamMethod, @GrpcStreamCall) imported from "
        "@nestjs/microservices serves the rpc NestJS routes to it: of the "
        "service named (a string literal or a string constant followed "
        "through imports; by default the class's name), the rpc named (by "
        "default the method's name with its first letter capitalized), as "
        "the proto writes it or in lowerCamel. Test files are not read; "
        "where the controller is registered is not checked.",
    )
)
GRPC_SERVER_RULES[grpc_contracts.NEST_CONTROLLER] = register_rule(
    EvidenceRule(
        grpc_contracts.NEST_CONTROLLER,
        "pattern_matched",
        "A TypeScript class decorated with a function (followed through "
        "imports) whose body applies @nestjs/microservices's GrpcMethod (or "
        "a streaming form) for one service X, as ts-proto's generated "
        "XControllerMethods() does; the class's method named as an rpc of X "
        "(lowerCamel) serves it. Test files are not read; where the "
        "controller is registered is not checked.",
    )
)
# The registration is matched by its generated name; the Go type checker
# gives the serving value's type. Contract coverage reports sites as
# parser_rules, so these are pattern_matched like the other site rules.
GRPC_SERVER_RULES.update(
    {
        rule_id: register_rule(EvidenceRule(rule_id, "pattern_matched", description))
        for rule_id, description in (
            (
                grpc_contracts.GO_REGISTER_TYPED,
                "pb.RegisterXServer(server, v) registers v for service X, and the "
                "Go type checker gives v's static type T (not an interface); the "
                "method of T's method set (with *T's) named as this rpc, which "
                "the module declares, serves it.",
            ),
            (
                grpc_contracts.GO_CONNECT_HANDLER,
                "xconnect.NewXHandler(v, ...), the handler protoc-gen-connect-go "
                "generates for service X, serves v, and the Go type checker gives "
                "v's static type T (not an interface); the method of T's method "
                "set named as this rpc, which the module declares, serves it over "
                "Connect, gRPC and gRPC-Web.",
            ),
            (
                grpc_contracts.GO_SERVER_IMPLEMENTER,
                "pb.RegisterXServer(server, v) or xconnect.NewXHandler(v, ...) "
                "registers v whose static type is an interface I (a struct "
                "field, an option); the Go type checker finds each type T the "
                "module declares outside tests and generated files whose value "
                "or pointer implements I, and the method of T named as this rpc "
                "serves it. Several implementers each serve it.",
            ),
            (
                grpc_contracts.GO_GENERATED_REGISTRATION,
                "A call passes v to a parameter, of a function in generated "
                "code, whose interface I generated code dispatches the rpc to: "
                "a generated function calls I's method of the rpc's name beside "
                "the rpc's wire name ('/package.Service/Method'), whatever the "
                "generator names I or the function. The Go type checker gives "
                "v's static type T (implementers of an interface, as for the "
                "implementer rule); T's method named as this rpc serves it.",
            ),
        )
    }
)
GRAPHQL_RESOLVER_RULES = {
    "nestjs-graphql": register_rule(
        EvidenceRule(
            "service-contracts.nestjs-graphql-resolver",
            "pattern_matched",
            "A method of a class decorated @Resolver carries @Query, @Mutation or "
            "@Subscription imported from @nestjs/graphql; the root field is the "
            "decorator's literal name, the name of its options, or the method's "
            "name, in the GraphQL server of the file's Node package.",
        )
    ),
    "resolver-map": register_rule(
        EvidenceRule(
            "service-contracts.graphql-resolver-map",
            "pattern_matched",
            "In a Node package that depends on a GraphQL server taking resolver "
            "maps (Apollo Server, graphql-tools, GraphQL Yoga, Mercurius), a "
            "member with a literal name of an object literal under a Query, "
            "Mutation or Subscription key resolves that root field.",
        )
    ),
    "strawberry": register_rule(
        EvidenceRule(
            "service-contracts.strawberry-resolver",
            "pattern_matched",
            "A class passed to strawberry.Schema as query, mutation or "
            "subscription (or merged into one by merge_types, or inherited by "
            "one, as the scip-python index resolves the names) has a method "
            "decorated with a Strawberry field, mutation, subscription or "
            "connection, or an attribute assigned or annotated as one; the "
            "root field is its literal name= or the camel-cased Python name, "
            "in the GraphQL server of the file's project.",
        )
    ),
    "graphene": register_rule(
        EvidenceRule(
            "service-contracts.graphene-resolver",
            "pattern_matched",
            "A class passed to graphene.Schema as query, mutation or "
            "subscription (or inherited by one, as the scip-python index "
            "resolves the names) has an attribute assigned a call; the root "
            "field is its literal name= or the camel-cased Python name, "
            "resolved by the class's resolve_<name> method, the resolver= "
            "function, or the mutation class's mutate, in the GraphQL server "
            "of the file's project.",
        )
    ),
    "ariadne": register_rule(
        EvidenceRule(
            "service-contracts.ariadne-resolver",
            "pattern_matched",
            "A literal field name given to field() or set_field() of a name "
            "bound once to Ariadne's QueryType, MutationType, SubscriptionType "
            "or ObjectType of a root name: that root field, in the GraphQL "
            "server of the file's project.",
        )
    ),
}

GRAPHQL_DOCUMENT_RULE = register_rule(
    EvidenceRule(
        "service-contracts.repository-contains-graphql",
        "resolved",
        "The repository has this GraphQL document (*.graphql, *.gql) at this path.",
    )
)
SQL_FILE_RULE = register_rule(
    EvidenceRule(
        "service-contracts.repository-contains-sql",
        "resolved",
        "The repository has this SQL file (*.sql) at this path.",
    )
)
LISTED_FILE_RULE = register_rule(
    EvidenceRule(
        "service-contracts.repository-contains-file",
        "resolved",
        "The repository has this file at this path.",
    )
)
GRAPHQL_CLIENT_RULE = register_rule(
    EvidenceRule(
        "service-contracts.graphql-client-operation",
        "pattern_matched",
        "An operation in a GraphQL template or .graphql file of a Node package "
        "that depends on a GraphQL client (Apollo Client, urql, graphql-request, "
        "Relay) selects a root field that exactly one GraphQL server of the "
        "repository resolves, or, when none resolves it, that exactly one "
        "declares.",
    )
)

_GO_ENV_TEXT = (
    "The type checker (go/types) resolves the call to the standard "
    "library's {}, and folds its argument (constants, locals assigned once) "
    "to the variable's name."
)
_PYTHON_ENV_TEXT = (
    "Python code reads the variable through {}, where os (or the name "
    "used) is what the file's import statements bind, with the name folded "
    "from string literals and names assigned once."
)
_JS_ENV_TEXT = (
    "JavaScript or TypeScript code reads the variable as a member of {}, "
    "the name written or folded from string literals and names assigned "
    "once. process is Node's global: the file binds no other process."
)
DATASTORE_RULES = {
    client: register_rule(
        EvidenceRule(
            f"service-contracts.datastore-{client}",
            "resolved",
            text,
        )
    )
    for client, text in (
        (
            "go-redis",
            "The Go type checker resolves the call to a go-redis client method.",
        ),
        (
            "go-redsync",
            "The Go type checker resolves the call to a go-redsync method, "
            "a lock held in Redis.",
        ),
        *(
            (
                client,
                f"The SCIP index resolves the call to a {client} method.",
            )
            for client in ("ioredis", "node-redis", "redlock")
        ),
        (
            "redis-py",
            "The SCIP index (scip-python) resolves the call to a method of a "
            "class of a Redis client distribution: redis (redis-py, with its "
            "asyncio and cluster clients), aioredis, coredis or valkey.",
        ),
    )
}
CONFIG_READ_RULES = {
    "go": register_rule(
        EvidenceRule(
            "service-contracts.config-read-go",
            "resolved",
            "go/types: a chain of struct fields through a struct type that "
            "the repository decodes from a file's contents (in one function, "
            "a value read by os.ReadFile or os.Open, or built from one, "
            "reaches a JSON, YAML, TOML or XML decoder with the address of a "
            "variable of that type, or of a type whose fields hold it), one "
            "of them json- or yaml-tagged, keyed by the fields' json (else "
            "yaml) tags or names, lowercased (cfg.Redis.Address: "
            "redis.address). The key is the deployed configuration files' "
            "key of that path.",
        )
    ),
}
# A destination read from the repository's configuration documents.
EXAMPLE_ENVIRONMENT_RULE = register_rule(
    EvidenceRule(
        "service-contracts.example-environment-value",
        "pattern_matched",
        "The linked text holds an environment variable's value that only an "
        "example dotenv file sets (.env.example, .env.sample, .env.template "
        "and the like, read where a directory has no other dotenv file): "
        "the value the repository documents for the variable, not one a "
        "deployment or a dotenv file in use is shown to set. The link's own "
        "rule is kept as site_rule; environment_from names the file and "
        "variable.",
    )
)


CONFIG_VALUE_RULE = register_rule(
    EvidenceRule(
        "service-contracts.config-document-value",
        "name_matched",
        "go/types: the destination is a chain of struct fields through a "
        "struct type the repository decodes its configuration into (a "
        "JSON, YAML, TOML or XML decoder given the contents of a file read "
        "by os.ReadFile or os.Open, or a library that reads configuration "
        "files itself: viper, koanf, cleanenv, go-zero conf), keyed by the "
        "field tags that decoder reads (else the field names); the text is "
        "the one the repository's configuration documents (YAML, JSON and "
        "TOML files that are not package, build, deployment or API "
        "manifests) nearest the reading file (the deepest directory holding "
        "both) set at that key path, matched without case. scip-python: "
        "the destination is read by subscripts or .get from the mapping a "
        "YAML, JSON or TOML loader the index resolves (yaml.safe_load, "
        "json.load, tomllib.load) returns for a file whose path is fixed "
        "in the code (text, __file__, pathlib and os.path joins of them); "
        "the text is the one that file sets at that key path, matched with "
        "case. "
        "TypeScript "
        "compiler (JavaScript/TypeScript): the destination is a setting "
        "read by key path from node-config (the npm package config) or "
        "convict, as the compiler resolves the name to the package; the "
        "text is the one node-config's documents in the configuration "
        "directory of the reading file's package set at that path (default "
        "and local, and the deployment's files where the deployments set "
        "NODE_ENV), or convict's schema default, unless the deployments set "
        "the variable mapped to it. site_rule is the call's own rule.",
    )
)
# A broker that is also a datastore read here: its channels live on it.
DATASTORE_CHANNEL_RULE = register_rule(
    EvidenceRule(
        "service-contracts.datastore-channel",
        "resolved",
        "The channel is published or subscribed through a client of this "
        "datastore's library (Redis pub/sub), so it lives on the datastore: "
        "when the datastore is down, its publishers and subscribers are too.",
    )
)
# A datastore at one address (or of unknown address) is one of the store's.
DATASTORE_INSTANCE_RULE = register_rule(
    EvidenceRule(
        "service-contracts.datastore-instance",
        "resolved",
        "The repository builds clients of this store from more than one "
        "address; this Datastore holds the uses in the projects (the nearest "
        "build manifest) that build theirs from one address, or, of unknown "
        "address, the uses in projects that build none.",
    )
)
DATASTORE_DECLARED_RULE = register_rule(
    EvidenceRule(
        "service-contracts.datastore-script-declared-client",
        "name_matched",
        "A method call on this.<field>, or the field handed on as an argument, "
        "array element or object property value, where the class declares the "
        "field (or a constructor parameter property) with one type imported "
        "from ioredis, redis or @redis/client by name.",
    )
)
DATASTORE_ADDRESS_RULES = {
    "script-config": register_rule(
        EvidenceRule(
            "service-contracts.datastore-address-script-config",
            "name_matched",
            "SCIP resolves the call to a Redis client constructor (ioredis, "
            "node-redis) or to a repository function that passes its "
            "parameters to one; the option the library takes the address "
            "from (ioredis's host, port, path or URL argument, node-redis's "
            "url or socket) is built from a configuration chain "
            "(config.redis.address), keyed by the chain after its root "
            "object; the key joins the deployed configuration files' key of "
            "that name.",
        )
    ),
    "script-env": register_rule(
        EvidenceRule(
            "service-contracts.datastore-address-script-env",
            "name_matched",
            "SCIP resolves the call to a Redis client constructor (ioredis, "
            "node-redis) or to a repository function that passes its "
            "parameters to one; the option the library takes the address "
            "from is built from process.env.NAME.",
        )
    ),
    "config": register_rule(
        EvidenceRule(
            "service-contracts.datastore-address-config",
            "name_matched",
            "go/types: the address field of the client's options is a chain "
            "of struct fields, keyed by their json (else yaml) tags or "
            "names, else as the decoder filling its type keys them; the key "
            "joins the deployed configuration files' key of that name.",
        )
    ),
    "env": register_rule(
        EvidenceRule(
            "service-contracts.datastore-address-env",
            "resolved",
            "go/types: the address field of the client's options is an "
            "environment lookup with a constant name, or a struct field an "
            "env library (cleanenv, caarlos0/env, envconfig, go-envconfig) "
            "sets from the variable its tag names, for a type the library "
            "is given.",
        )
    ),
    "python-env": register_rule(
        EvidenceRule(
            "service-contracts.datastore-address-python-env",
            "resolved",
            "scip-python resolves the call to building a Redis client "
            "(redis-py, aioredis, coredis or valkey: a client or pool class, "
            "or from_url), and the argument the library takes the address "
            "from (from_url's url; host, port, unix_socket_path) is built "
            "from this variable: an environment read in it, or in the value "
            "of a name it uses (bound once in the file, or a module-level "
            "assignment or settings field of another module the index "
            "resolves it to).",
        )
    ),
}
ERROR_CODE_RULES = {
    "catch": register_rule(
        EvidenceRule(
            "service-contracts.error-code-catch",
            "resolved",
            "A comparison of an error's .code with a member (===, ==, !==, "
            "!=), or a case of a switch on a .code, reacts to that code; the "
            "SCIP index names the member's declaration, which keys the code.",
        )
    ),
    "raise": register_rule(
        EvidenceRule(
            "service-contracts.error-code-raise",
            "resolved",
            "A new expression passes a member whose declaration the SCIP "
            "index names, and code elsewhere compares an error's .code with "
            "that same declaration (service-contracts.error-code-catch): "
            "the new raises that code.",
        )
    ),
}
ENV_READ_RULES = {
    **{
        function: register_rule(
            EvidenceRule(
                f"service-contracts.env-{language}-library",
                "pattern_matched",
                f"The code refers (as the {indexer} index resolves the name) "
                f"to a function or class of an installed {kind} whose "
                "non-test source, as installed for the index, reads the "
                f"variable with {how} and this constant name (a literal"
                f"{constant}) in the file that declares it when that file "
                "loads, or in code the function (a class's constructor) "
                f"reaches through calls inside the {kind}: {follows}. Calls "
                "on values of unknown type, and code in other packages, are "
                "not followed. What the declaring file reads when it loads is "
                "placed at the import of the symbol; what the function reaches "
                "at the first other reference in each function. via names the "
                "package and where it reads the variable.",
            )
        )
        for function, language, indexer, kind, how, constant, follows in (
            (
                "library os.environ",
                "python",
                "scip-python",
                "distribution",
                "os.environ[...], os.environ.get or os.getenv",
                " or a module- or class-level string constant of the distribution",
                "names its module defines or imports, self/cls/super() "
                "methods of the class and its bases, functions of imported "
                "modules, and functions a module-level name is bound to; a "
                "symbol the index only sees as a stub in the workspace is "
                "read in the installed distribution owning its module",
            ),
            (
                "library process.env",
                "javascript",
                "scip-typescript",
                "npm package",
                "process.env.NAME or process.env['NAME']",
                "",
                "functions the file defines or imports by name from another "
                "of its files (require or import of a relative path), "
                "functions of a module so imported, and this.method() in the "
                "same file",
            ),
        )
    },
    "library os.Getenv": register_rule(
        EvidenceRule(
            "service-contracts.env-go-library",
            "pattern_matched",
            "The code calls a function or method (resolved by the Go type "
            "checker) of a package outside the module and the standard "
            "library whose own non-test source, as the go command finds it, "
            "calls os.Getenv or os.LookupEnv with this constant name (a "
            "literal or a constant the package declares) in the called "
            "function, in a function of the package it reaches through calls "
            "(f() to the package's function, recv.M() on a method's own "
            "receiver to the type's method, any call the type checker "
            "resolves to the package, and an interface call to the method of "
            "each type of the package implementing it), or when the package "
            "loads (init functions, package-level variables). Placed at the "
            "first such call in each function; via names the package and "
            "where it reads the variable. Code in other packages and methods "
            "of unresolved values are not followed.",
        )
    ),
    **{
        function: register_rule(
            EvidenceRule(
                "service-contracts.env-go-" + function.lower().replace(".", "-"),
                "resolved",
                _GO_ENV_TEXT.format(function),
            )
        )
        for function in environment_reads.GO_LOOKUPS.values()
    },
    **{
        function: register_rule(
            EvidenceRule(
                "service-contracts.env-python-" + function.replace(".", "-"),
                "pattern_matched",
                _PYTHON_ENV_TEXT.format(function),
            )
        )
        for function in (
            "os.getenv",
            "os.environ",
            "os.environ.get",
            "os.environ.setdefault",
            "os.environ.pop",
        )
    },
    **{
        function: register_rule(
            EvidenceRule(
                "service-contracts.env-script-" + function.replace(".", "-"),
                "pattern_matched",
                _JS_ENV_TEXT.format(function),
            )
        )
        for function in ("process.env", "import.meta.env")
    },
    **{
        function: register_rule(
            EvidenceRule(
                "service-contracts.env-go-set-" + function.lower().replace(".", "-"),
                "resolved",
                "The type checker (go/types) resolves a keyed composite literal "
                f"to {function} and folds its Name (constants, locals assigned "
                "once): the code sets this variable for a container it starts.",
            )
        )
        for function in environment_reads.GO_ENV_SETTERS.values()
    },
    "pydantic-settings": register_rule(
        EvidenceRule(
            "service-contracts.env-python-pydantic-settings",
            "resolved",
            "A field of a pydantic settings class: the scip-python index names "
            "pydantic's BaseSettings (pydantic v1 or pydantic-settings) among "
            "the class's bases, directly or through the repository's own "
            "classes, and the field reads the variable named by the class's "
            "env_prefix and the field's name, or by its Field alias as written. "
            "A class matching names without case reads the spelling the "
            "deployments running the file set, else the name in upper case.",
        )
    ),
}
CONDITION_RULE = register_rule(
    EvidenceRule(
        "service-contracts.k8s-status-condition",
        "pattern_matched",
        "Go code sets a Kubernetes status condition type K (a literal of a "
        "condition type with Type: K) or reads one that code sets (a call "
        "of apimachinery's pkg/api/meta condition helpers, or of any "
        "function passed a slice of conditions, with K as an argument, or a "
        "comparison of a condition's Type with K), as the Go type checker "
        "resolves them. A condition type is metav1.Condition, or a struct "
        "with a string Type field and a Status field declared in a package "
        "that declares a Kubernetes object type (one embedding TypeMeta); K "
        "is a string constant the checker folds.",
    )
)
METADATA_RULE = register_rule(
    EvidenceRule(
        "service-contracts.k8s-metadata-key",
        "pattern_matched",
        "Go code writes (m[K] = v, or a key of a map literal given as an "
        "ObjectMeta's Annotations/Labels, stored into one, passed to "
        "SetAnnotations/SetLabels or initializing a variable that is) or "
        "reads (m[K]) the Kubernetes annotation or label key K, where m is "
        "an apimachinery ObjectMeta's Annotations or Labels field, the "
        "result of GetAnnotations()/GetLabels(), or a local variable the "
        "file stores into one, as the Go type checker resolves them; K is a "
        "string constant the checker folds, or an unexported package variable "
        "only ever given one string.",
    )
)
JSONRPC_GO_CALL_RULE = register_rule(
    EvidenceRule(
        "service-contracts.jsonrpc-go-call",
        "pattern_matched",
        "The type checker (go/types) resolves the call to Call, Notify or "
        "DispatchCall of github.com/sourcegraph/jsonrpc2 and folds its method "
        "argument (constants, locals assigned once) to this JSON-RPC method.",
    )
)
JSONRPC_GO_HANDLER_RULE = register_rule(
    EvidenceRule(
        "service-contracts.jsonrpc-go-handler",
        "pattern_matched",
        "The type checker (go/types) resolves a switch on, or a comparison "
        "with, the Method field of github.com/sourcegraph/jsonrpc2's Request "
        "and folds the case value to this JSON-RPC method: the server "
        "dispatches it in the declaration around the case.",
    )
)
JSONRPC_SCRIPT_RULE = register_rule(
    EvidenceRule(
        "service-contracts.jsonrpc-script-connection",
        "pattern_matched",
        "A script that imports vscode-jsonrpc (or vscode-languageserver, "
        "vscode-languageserver-protocol, vscode-languageclient, which build "
        "on it) calls sendRequest or sendNotification (a request) or "
        "onRequest or onNotification (a handler) with this method: a string, "
        'a vscode-jsonrpc message type (new RequestType("m")) the file '
        "declares or imports from a repository module the TypeScript "
        "compiler resolves, or a string the folder gives. The receiver is "
        "not type-checked.",
    )
)
JSONRPC_PROXY_RULE = register_rule(
    EvidenceRule(
        "service-contracts.jsonrpc-proxy-interface",
        "pattern_matched",
        "A TypeScript file names the interface (or a type parameter bound by "
        "it) as the type argument of JsonRpcProxy, JsonRpcProxyFactory, "
        "RpcProxy or RpcProxyFactory imported from @theia/core, whose "
        "messaging proxies call a target's methods by name; this method of it, or of an interface it "
        "extends, serves the JSON-RPC method of its name. The interface is "
        "found by name, declared once in the repository.",
    )
)
GRPC_GO_TYPED_CALL_RULE = register_rule(
    EvidenceRule(
        grpc_contracts.GO_TYPED_CLIENT_RULE,
        "pattern_matched",
        "go/types resolves the call to a method of a generated gRPC or "
        "Connect client type (XServiceClient) whose service a .proto file "
        "declares; the rpc is the method of that name.",
    )
)
GRPC_GO_WIRE_CALL_RULE = register_rule(
    EvidenceRule(
        grpc_contracts.GO_WIRE_CLIENT_RULE,
        "pattern_matched",
        "go/types resolves the call to a method of a generated type whose "
        "body holds the wire name of the rpc of its name "
        "('/package.Service/Method', a literal or a constant), or to a "
        "method of that name through an interface such a type implements "
        "(not one generated code dispatches the server's rpcs to); the call "
        "sends that rpc, whatever the generator names the stub.",
    )
)
GRPC_CONNECT_CALL_RULE = register_rule(
    EvidenceRule(
        "service-contracts.grpc-connect-client-call",
        "pattern_matched",
        "A TypeScript or JavaScript method call on a Connect or nice-grpc "
        "client of service X: a createPromiseClient/createClient/"
        "createCallbackClient/factory.create call whose first argument is "
        "the generated descriptor of X (protoc-gen-connect-es typeName or "
        "ts-proto fullName), a call of a repository function that returns "
        "such a factory call on its first parameter, or a value declared "
        "PromiseClient<typeof X>, Client<typeof X>, CallbackClient<typeof X> "
        "or ts-proto's XClient, or a new of a grpc-js client class made by "
        "makeGenericClientConstructor(definition, 'pkg.X') (ts-proto's grpc-js "
        "output, whose same-named interface types it too); descriptors, "
        "client classes, wrappers and exported clients "
        "are followed through relative, tsconfig-path and workspace-package "
        "imports, and the receiver is a name bound in its file only to "
        "clients of X. The method names one of X's rpcs. The transport's "
        "address is not read.",
    )
)
GRPC_NEST_CALL_RULE = register_rule(
    EvidenceRule(
        "service-contracts.grpc-nest-client-call",
        "pattern_matched",
        "A TypeScript or JavaScript method call on a NestJS gRPC client: "
        "the value of x.getService(name) in a file importing from "
        "@nestjs/microservices (ClientGrpc), with name a string literal or "
        "a string constant followed through imports (ts-proto's "
        "X_SERVICE_NAME); the client is followed as Connect clients are "
        "(names bound in the file only to it, this.x fields, exported "
        "values). The method names an rpc of the service of that name, as "
        "the proto writes it or in lowerCamel. The client's address and "
        "package options are not read.",
    )
)
GRPC_CALL_RULE = register_rule(
    EvidenceRule(
        grpc_contracts.STUB_CALL,
        "pattern_matched",
        "A method is called on a stub of service X built by its generated "
        "factory (NewXClient, XStub, XGrpc.newStub/newBlockingStub/"
        "newFutureStub, new pkg.X, or new m.XClient for a grpc-tools *_grpc_pb "
        "module m), directly or through a name bound in the "
        "same file only to stubs of X; in C#, a value of the generated type "
        "X.XClient (new, or a parameter, field, property, local or method "
        "result declared with it, looked up in its enclosing scope); X is "
        "declared by exactly one proto "
        "package and the method names one of its rpcs. The channel's target "
        "address is not read.",
    )
)


CARRIES_MESSAGE_RULE = register_rule(
    EvidenceRule(
        "service-contracts.go-signature-carries-message",
        "resolved",
        "The Go type checker (go/types) reads the protobuf message types "
        "(named types whose pointer has protoc-gen-go's ProtoReflect method) "
        "that each linked Go stub call of a gRPC method passes or receives, "
        "type arguments of generic stream types included; a Go function or "
        "method whose parameter or result types are built from one of them "
        "(through pointers, slices, arrays, maps, channels and type "
        "arguments) carries that method's messages. Set only when every "
        "linked client call and handler of the method is Go and fully "
        "type-checked.",
    )
)

PROTO_FILE_RULE = register_rule(
    EvidenceRule(
        "service-contracts.proto-file",
        "resolved",
        "protoc (grpcio-tools) compiles the repository's .proto file at this path.",
    )
)
PROTO_TYPE_RULE = register_rule(
    EvidenceRule(
        "service-contracts.proto-type",
        "resolved",
        "protoc's descriptor of a compiled .proto file declares this message "
        "or enum type (DECLARES), a nested type inside its message (CONTAINS) "
        "and each field of a message (HAS_FIELD) with its number, type, "
        "label, map key, oneof and JSON name. Map entry messages are their "
        "field's map, not a type.",
    )
)
PROTO_FIELD_TYPE_RULE = register_rule(
    EvidenceRule(
        "service-contracts.proto-field-type",
        "resolved",
        "protoc resolves the message or enum type a field (a map field: its "
        "value) holds to a type of a compiled .proto file of the repository.",
    )
)
PROTO_GO_TYPE_RULE = register_rule(
    EvidenceRule(
        "service-contracts.go-generated-proto-type",
        "resolved",
        "The Go type checker reads the protoimpl.TypeBuilder protoc-gen-go "
        "writes in a generated file: protobuf decodes its RawDescriptor, and "
        "its GoTypes give the Go type of each enum and message of that "
        "descriptor, in protobuf-go's flattened ordering (NumEnums and "
        "NumMessages must match the descriptor). The Go type is generated "
        "from the type of that full name in the repository's .proto files.",
    )
)
PROTO_PY_MODULE_RULE = register_rule(
    EvidenceRule(
        "service-contracts.python-generated-proto-module",
        "resolved",
        "A Python module passes a bytes literal to AddSerializedFile of a "
        "descriptor pool, or as serialized_pb to FileDescriptor, imported "
        "from google.protobuf (protoc's Python generator, read with Python's "
        "ast); protobuf decodes it, and the module is generated from each "
        "message or enum of that full name in the repository's .proto files.",
    )
)
PROTO_JS_MODULE_RULE = register_rule(
    EvidenceRule(
        "service-contracts.js-generated-proto-module",
        "resolved",
        "A JavaScript module generated by protoc-gen-js (google-protobuf, as "
        "grpc-web and grpc-tools use it) registers each type with "
        "goog.exportSymbol('proto.<full name>'), goog bound to "
        "require('google-protobuf') as the TypeScript compiler resolves it; "
        "the module is generated from the message or enum of that full name "
        "in the repository's .proto files.",
    )
)
PROTO_ES_TYPE_RULE = register_rule(
    EvidenceRule(
        "service-contracts.ts-generated-proto-type",
        "resolved",
        "protobuf-es generated code, read with the TypeScript compiler: the "
        "type a schema const's GenMessage or GenEnum annotation names, the "
        "const being messageDesc(file, i, ...) or enumDesc(file, ...) "
        "indexing the FileDescriptorProto that fileDesc embeds (decoded by "
        "protobuf); a type alias Message<'<full name>'>; or a class extending Message "
        "with static typeName '<full name>' (protobuf-es 1) or an enum "
        "passed to proto3.util.setEnumType with its full name. It is "
        "generated from the message or enum of that full name in the "
        "repository's .proto files.",
    )
)
PROTO_TS_PROTO_RULE = register_rule(
    EvidenceRule(
        "service-contracts.ts-proto-generated-type",
        "name_matched",
        "A TypeScript file exporting const protobufPackage = '<package>' "
        "(ts-proto's output, which embeds no descriptor or type names) "
        "declares a type, interface or enum named as ts-proto names "
        "a message or enum of that package in the repository's .proto files: "
        "its nested path joined with '_' (Outer_Inner).",
    )
)
PROTO_RPC_MESSAGE_RULE = register_rule(
    EvidenceRule(
        "service-contracts.grpc-method-message",
        "resolved",
        "protoc resolves an rpc's request (input_type) or response "
        "(output_type) to a message of a compiled .proto file of the "
        "repository; every copy of the rpc agrees.",
    )
)

# Rules of this tool's edges that are not contract sites (HANDLES,
# REQUESTS, PUBLISHES, CONSUMES): what a site's code or contract carries.
# Contract coverage counts sites only, so these may be resolved.
NON_SITE_RULES = frozenset(
    {
        CARRIES_MESSAGE_RULE.rule_id,
        CONFIG_VALUE_RULE.rule_id,
        PROTO_FILE_RULE.rule_id,
        # The repository holds an SQL file whose sites are read; the sites
        # themselves carry their own rules.
        SQL_FILE_RULE.rule_id,
        PROTO_TYPE_RULE.rule_id,
        PROTO_FIELD_TYPE_RULE.rule_id,
        PROTO_RPC_MESSAGE_RULE.rule_id,
        PROTO_GO_TYPE_RULE.rule_id,
        PROTO_FIELD_MEMBER_RULE.rule_id,
        PROTO_PY_MODULE_RULE.rule_id,
        PROTO_JS_MODULE_RULE.rule_id,
        PROTO_ES_TYPE_RULE.rule_id,
        PROTO_TS_PROTO_RULE.rule_id,
        # Environment reads link code to a variable, not to a contract.
        *(rule.rule_id for rule in ENV_READ_RULES.values()),
        # Datastore uses link code to its datastore, not to another
        # service's contract site; no coverage family counts them.
        *(rule.rule_id for rule in DATASTORE_RULES.values()),
        *(rule.rule_id for rule in DATASTORE_ADDRESS_RULES.values()),
        *(rule.rule_id for rule in CONFIG_READ_RULES.values()),
        DATASTORE_DECLARED_RULE.rule_id,
        # A channel's link to the datastore that carries it.
        DATASTORE_CHANNEL_RULE.rule_id,
        DATASTORE_INSTANCE_RULE.rule_id,
        # Error codes link code to the failure mode it raises or handles.
        *(rule.rule_id for rule in ERROR_CODE_RULES.values()),
    }
    | {rule.rule_id for rule in PAYLOAD_RULES.values()}
    | {rule.rule_id for rule in MESSAGE_PAYLOAD_RULES.values()}
    | {rule.rule_id for rule in GO_PAYLOAD_RULES.values()}
    | {rule.rule_id for rule in GO_HELPER_PAYLOAD_RULES.values()}
    | {rule.rule_id for rules in SENT_PAYLOAD_RULES.values() for rule in rules.values()}
    | {rule.rule_id for rule in CLIENT_REPLY_RULES.values()}
    | {rule.rule_id for rule in CLIENT_BODY_RULES.values()}
    | {_GO_KAFKA_VALUE_RULE.rule_id}
    | {rule.rule_id for rule in FIELD_TYPE_RULES.values()}
)


def non_site_rules():
    """NON_SITE_RULES and the rules of the payload types plugins read
    (``ROUTE_PAYLOADS``)."""
    return NON_SITE_RULES | {
        rule.rule_id
        for reader in route_payload_readers().values()
        for rule in reader.rules.values()
    }


_BINDER_TYPES = {"rabbit": "amqp", "kafka": "kafka", "kstream": "kafka"}


def _build_unread(maven, module):
    """True when a module's build, or one it depends on, is not fully read:
    neither a pom.xml nor a Gradle file, or a Gradle project() not found."""
    if module not in maven.dependencies:
        return True
    pending, seen = [module], set()
    while pending:
        current = pending.pop()
        if current in seen:
            continue
        seen.add(current)
        if current in maven.unresolved:
            return True
        pending += [
            m
            for artifact in maven.dependencies.get(current, [])
            for m in maven.artifacts.get(artifact, [])
        ]
    return False


def _binder_name(single, binding):
    name = single(f"spring.cloud.stream.bindings.{binding}.binder") or single(
        "spring.cloud.stream.default-binder", "spring.cloud.stream.defaultBinder"
    )
    if name is None or "${" in name:
        return None
    return single(f"spring.cloud.stream.binders.{name}.type") or name


def _binders(config, marker, binding, binders):
    """[(broker, Compose services)] a binding uses in a service with
    ``binders`` (kafka, amqp): the only one; with several, the binder its
    ``spring.cloud.stream.bindings.<binding>.binder`` or the service's
    ``spring.cloud.stream.default-binder`` names, by
    ``spring.cloud.stream.binders.<name>.type`` or the standard names.

    Those keys are read in the default profile, or, for a module that
    Compose services build, in each service with its active profiles: one
    entry per broker, with the services that use it. A service whose binder
    is not read gives (None, [service])."""
    if len(binders) == 1:
        units = tuple(sorted(u.label for u in config.units(marker)))
        return [(next(iter(binders)), units)]
    keys = (
        "spring.cloud.stream.default-binder",
        "spring.cloud.stream.defaultBinder",
    )
    units = config.units(marker)
    if not units:

        def single(*keys):
            found = {
                v for k in keys for v in config.values(marker, k, default_profile=True)
            }
            return next(iter(found)) if len(found) == 1 else None

        kind = _binder_name(single, binding)
        broker = _BINDER_TYPES.get(kind)
        return [(broker if broker in binders else None, ())]
    per_unit = {}
    for key in (
        f"spring.cloud.stream.bindings.{binding}.binder",
        *keys,
    ):
        for label, value in config.deployment_values(marker, key).items():
            per_unit.setdefault(label, {})[key] = value
    grouped = {}
    for label in sorted(per_unit):
        values = per_unit[label]

        def single(*names, values=values, label=label):
            found = {values.get(n) for n in names} - {None}
            if not found and names[0].startswith("spring.cloud.stream.binders."):
                value = config.deployment_values(marker, names[0]).get(label)
                found = {value} - {None}
            return next(iter(found)) if len(found) == 1 else None

        kind = _binder_name(single, binding)
        broker = _BINDER_TYPES.get(kind)
        grouped.setdefault(broker if broker in binders else None, []).append(label)
    return [(broker, tuple(labels)) for broker, labels in grouped.items()]


def _stream_endpoints(root, config, sites, repo_url):
    """Message endpoints of Spring Cloud Stream binding sites, one per
    service that runs the code (see ``service_contracts.cloud_stream``)."""
    if not sites:
        return [], []
    maven = MavenModules(root)
    endpoints, unread = [], []
    placed = []
    for site in sites:
        module = _module_root(root, site.file)
        if module is None:
            if site.function is None:
                unread.append(
                    MessageUnread(site.file, site.line, site.role, "no_module")
                )
            continue
        module = module.as_posix()
        if config.service(site.file)[0] is not None:
            deploying = [module]
        else:
            deploying = [
                m
                for m in maven.dependents(module)
                if config.service(f"{m}/pom.xml")[0] is not None
            ]
        if not deploying and (
            site.function is None
            or maven.binders(module)
            or _build_unread(maven, module)
        ):
            # A functional bean is only a binding in a stream application.
            unread.append(MessageUnread(site.file, site.line, site.role, "no_service"))
        placed.append((site, module, deploying))
    # The functional beans each service runs, for its function definition.
    functions = {}
    for site, _, deploying in placed:
        if site.function is not None:
            for current in deploying:
                functions.setdefault(current, set()).add(site.function)
    for site, module, deploying in placed:
        for current in deploying:
            marker = f"{current}/pom.xml"
            service = config.service(marker)[0]
            binders = maven.binders(current)
            if not binders:
                # A functional bean outside a stream application is no binding,
                # unless the build that would say so is not read.
                if site.function is None:
                    reason = "binder_unknown"
                elif _build_unread(maven, current):
                    reason = "build_not_read"
                else:
                    continue
                unread.append(MessageUnread(site.file, site.line, site.role, reason))
                continue
            binding = site.binding
            if site.function is not None:
                # spring.cloud.stream.function.definition is its older name.
                definition = sorted(
                    set(config.values(marker, "spring.cloud.function.definition"))
                    | set(
                        config.values(marker, "spring.cloud.stream.function.definition")
                    )
                )
                reason = None
                if len(definition) > 1 or any("${" in d for d in definition):
                    reason = "function_definition_not_literal"
                elif definition:
                    names = [n.strip() for n in re.split(r"[;,]", definition[0])]
                    if any("|" in n and site.function in n.split("|") for n in names):
                        reason = "function_composed"
                    elif site.function not in names:
                        reason = "function_not_bound"
                elif functions.get(current) != {site.function}:
                    # Without a definition, only a service's single
                    # functional bean is bound.
                    reason = "function_not_bound"
                renamed = config.values(
                    marker, f"spring.cloud.stream.function.bindings.{binding}"
                )
                if reason is None and renamed:
                    if len(renamed) == 1 and "${" not in renamed[0]:
                        binding = renamed[0]
                    else:
                        reason = "binding_not_literal"
                if reason is not None:
                    unread.append(
                        MessageUnread(site.file, site.line, site.role, reason)
                    )
                    continue
            used = _binders(config, marker, binding, binders)
            if any(broker is None for broker, _ in used):
                unread.append(
                    MessageUnread(site.file, site.line, site.role, "binder_unknown")
                )
            used = [(b, labels) for b, labels in used if b is not None]
            if not used:
                continue
            configured = config.values(
                marker, f"spring.cloud.stream.bindings.{binding}.destination"
            )
            if not configured:
                destination = binding
            elif len(configured) == 1 and "${" not in configured[0]:
                destination = configured[0]
            else:
                unread.append(
                    MessageUnread(
                        site.file, site.line, site.role, "destination_not_literal"
                    )
                )
                continue
            identity = config.identity(marker)[0]
            for binder, labels in used:
                key = f"{site.role} {service} {site.binding} {site.line}"
                endpoints.append(
                    MessageEndpoint(
                        id=identifier(
                            repo_url,
                            site.file,
                            key if len(used) == 1 else f"{key} {binder}",
                            "MessageEndpoint",
                            0,
                        ),
                        file=site.file,
                        line=site.line,
                        column=site.column,
                        declaration_id=site.declaration_id,
                        role=site.role,
                        broker=binder,
                        destination=(
                            destination + "/#" if binder == "amqp" else destination
                        ),
                        client=(
                            "spring-cloud-stream"
                            if site.function is None
                            else "spring-cloud-function"
                        ),
                        module=None if current == module else current,
                        service=None if current == module else service,
                        service_identity=identity,
                        deployed_as=labels,
                    )
                )
    return endpoints, unread


def _deployed(root, deployments, routes, requests):
    """Routes named after the one service the deployments running their
    file give, when their language gives none; Locust requests written
    without a host given the host of their deployments' ``--host``."""
    from dataclasses import replace

    routes = [
        r if r.service is not None else replace(r, service=deployments.service(r.file))
        for r in routes
    ]
    hosts = {}
    placed = []
    for request in requests:
        if request.client == "locust" and request.url.startswith("/"):
            if request.file not in hosts:
                units = deployments.running(request.file)
                found = {}
                for unit in units:
                    found.setdefault(
                        locust_host(command_line(root, unit), unit), []
                    ).append(unit.label)
                hosts[request.file] = (
                    next(iter(found.items()))
                    if len(found) == 1 and None not in found
                    else None
                )
            given = hosts[request.file]
            if given is not None:
                host, labels = given
                request = replace(
                    request,
                    url=host.rstrip("/") + request.url,
                    host_from=tuple(sorted(labels)),
                )
        placed.append(request)
    return routes, placed


def _gateways(root, config, sources):
    """Gateway routes: Spring Cloud Gateway routes in the configuration of
    the analyzed Java files' modules, nginx proxy locations in ``*.conf``
    and ``*.conf.template`` files and Caddyfile ``reverse_proxy`` handlers
    outside hidden and dependency folders, and
    YARP and Ocelot routes in the JSON configuration of analyzed C#
    projects."""
    routes, unread, seen = [], [], set()
    for coverage, _, _ in sources:
        if coverage.language != "java":
            continue
        for path in config.files(coverage.file):
            if path in seen or path.suffix not in (".yml", ".yaml"):
                continue
            seen.add(path)
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            if "gateway" not in text:
                continue
            found = spring_gateway_routes(path, text, path.relative_to(root).as_posix())
            routes.extend(found[0])
            unread.extend(found[1])
    for path in sorted(root.rglob("*.conf*")):
        relative = path.relative_to(root)
        if not path.is_file() or not (
            path.name.endswith(".conf") or path.name.endswith(".conf.template")
        ):
            continue
        if any(
            part.startswith(".") or part in ("node_modules", "vendor")
            for part in relative.parts[:-1]
        ) or _is_test_source(relative.as_posix()):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if "proxy_pass" not in text:
            continue
        found = nginx_routes(text, relative.as_posix())
        routes.extend(found[0])
        unread.extend(found[1])
    caddyfiles = []
    for directory, folders, files in os.walk(root):
        folders[:] = sorted(
            f
            for f in folders
            if not f.startswith(".") and f not in ("node_modules", "vendor")
        )
        caddyfiles.extend(
            Path(directory) / f
            for f in files
            if f.lower() == "caddyfile"
            or f.lower().startswith("caddyfile.")
            or f.lower().endswith(".caddyfile")
        )
    for path in sorted(caddyfiles):
        relative = path.relative_to(root)
        if _is_test_source(relative.as_posix()):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if "reverse_proxy" not in text:
            continue
        found = caddy_routes(text, relative.as_posix())
        routes.extend(found[0])
        unread.extend(found[1])
    # .NET gateways: YARP's ReverseProxy section and Ocelot routes in the
    # base JSON configuration of a project with analyzed C# sources. An
    # environment file (appsettings.Development.json, ocelot.Docker.json)
    # beside its base file (appsettings.json, ocelot.json) is an overlay for
    # one environment and is not read, as Spring profile documents are not.
    projects = {
        PurePosixPath(c.file).parent for c, _, _ in sources if c.language == "csharp"
    }
    for directory, folders, files in os.walk(root):
        folders[:] = sorted(
            f
            for f in folders
            if not f.startswith(".")
            and f not in ("node_modules", "vendor", "bin", "obj")
        )
        here = PurePosixPath(directory).relative_to(PurePosixPath(root))
        if not any(here in (p, *p.parents) for p in projects):
            continue
        names = {f for f in files if f.lower().endswith(".json")}
        for name in sorted(names):
            stem = name[: -len(".json")]
            if "." in stem and stem.rpartition(".")[0] + ".json" in names:
                continue
            try:
                text = (root / here / name).read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            relative = (here / name).as_posix()
            if name == "appsettings.json" and "ReverseProxy" in text:
                found = yarp_routes(text, relative)
            elif "UpstreamPathTemplate" in text:
                found = ocelot_routes(text, relative)
            else:
                continue
            routes.extend(found[0])
            unread.extend(found[1])
    return routes, unread


def _definition_values(indexed, scripts, file, name):
    """[(file, language, root, content, value node)] of the declarations the
    index resolves ``name`` (a node of the JavaScript/TypeScript ``file``)
    to: the initializer of a ``const`` it declares, or the value of an
    object literal's property it names."""
    if scripts is None:
        return []
    sites = indexed.definition_sites(
        file, name.start_point.row + 1, name.start_point.column
    )
    found = []
    for defined, line, column in sites or ():
        if defined not in scripts.sources:
            continue
        tree, content, language = scripts.sources[defined]
        point = (line - 1, column)
        node = tree.root_node.descendant_for_point_range(point, point)
        parent = node.parent if node is not None else None
        if parent is None:
            continue
        if parent.type == "pair" and parent.child_by_field_name("key") == node:
            value = parent.child_by_field_name("value")
        elif (
            parent.type == "variable_declarator"
            and parent.child_by_field_name("name") == node
            and parent.parent is not None
            and parent.parent.type == "lexical_declaration"
            and parent.parent.children[0].type == "const"
        ):
            value = parent.child_by_field_name("value")
        else:
            continue
        if value is not None:
            found.append((defined, language, tree.root_node, content, value))
    return found


def _symbols_at(indexed, file, node):
    """The SCIP symbols ``indexed`` records at ``node``'s start in ``file``."""
    return indexed.symbols(file, node.start_point.row + 1, node.start_point.column)


def _is_test_source(path):
    """A file of a Maven or Gradle test source set (``src/test/``), or a test
    file by its language's naming convention."""
    name = path.rpartition("/")[2]
    return (
        path.startswith("src/test/")
        or "/src/test/" in path
        or name.endswith("_test.go")
        or (name.startswith("test_") and name.endswith(".py"))
        or name.endswith("_test.py")
        or re.search(r"\.(test|spec)\.[cm]?[jt]sx?$", name) is not None
    )


def _config_paths(root, names):
    """Repository paths of files with one of ``names``, outside hidden,
    ``node_modules`` and ``vendor`` folders."""
    found = []
    for directory, folders, files in os.walk(root):
        folders[:] = sorted(
            f
            for f in folders
            if not f.startswith(".") and f not in ("node_modules", "vendor")
        )
        for name in sorted(files):
            if names(name) if callable(names) else name in names:
                found.append(
                    (PurePosixPath(directory) / name).relative_to(root).as_posix()
                )
    return found


def _script_constants(root, sources, packages_directory=None):
    """The repository's scripts with the TypeScript compiler's facts about
    them (``ts_facts``: string values of names, and how imports resolve)
    and the globals angular.json defines for them. With a
    ``packages_directory``, the facts are read in the copy of the workspace
    its packages are installed into (``prepare_once``), so the compiler
    types what library declarations give; the copy's files are the
    workspace's, at the same relative paths."""
    scripts = {
        coverage.file: (tree, content, coverage.language)
        for coverage, content, tree in sources
        if coverage.language in ("javascript", "typescript")
    }
    if not scripts:
        return None
    defines = []
    for path in _config_paths(root, ("angular.json",)):
        try:
            content = (root / path).read_bytes()
        except OSError:
            continue
        defines.extend(angular_defines(path, content))
    facts_root = root
    if packages_directory is not None:
        prepared = js_dependencies.prepare_once(root, packages_directory)
        if prepared["status"] in ("installed", "partial"):
            facts_root = Path(prepared["root"])
    facts = ts_facts.collect(
        facts_root,
        list(scripts),
        defines,
        unbuilt=js_dependencies.unbuilt_entries(facts_root, built_too=True),
        stand_ins=stand_in_configs(root),
        sent_members=_reply_members(),
    )
    return ScriptConstants(scripts, facts, defines)


def _reply_members():
    """{"methods": [...], "properties": [...], "received": [...]}: the
    members of router libraries' reply objects that send a reply body
    (``script_reply_objects``), whose values the TypeScript compiler types,
    and the member paths (with the string argument of a final method call,
    or null) request objects hold the request body at
    (``script_request_bodies``), whose expressions it types."""
    objects = script_reply_objects().values()
    bodies = {b for found in script_request_bodies().values() for b in found}
    return {
        "methods": sorted({m for o in objects for m in o.methods}),
        "properties": sorted({o.property for o in objects if o.property}),
        "received": sorted(
            {(b.path, b.argument) for b in bodies}, key=lambda r: (r[0], r[1] or "")
        ),
    }


# Build manifests: the nearest directory above a file with one of them is
# the project the file belongs to.
_MANIFESTS = (
    "package.json",
    "composer.json",
    "pom.xml",
    "build.gradle",
    "build.gradle.kts",
    "go.mod",
    "pyproject.toml",
    "setup.py",
    "requirements.txt",
    "Cargo.toml",
    "Gemfile",
)


def _workspace_projects(root):
    """Repository directories that a Nest CLI workspace file declares as
    the roots of its projects (``projects.<name>.root``)."""
    roots = set()
    for path in _config_paths(root, ("nest-cli.json",)):
        try:
            config = json.loads((root / path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        projects = config.get("projects") if isinstance(config, dict) else None
        if not isinstance(projects, dict):
            continue
        base = PurePosixPath(path).parent
        for entry in projects.values():
            where = entry.get("root") if isinstance(entry, dict) else None
            if isinstance(where, str) and where.strip("./"):
                roots.add(posixpath.normpath((base / where).as_posix()))
    return roots


def _repository_paths(root):
    """Every file of the repository at ``root``, as posix paths relative to
    it, leaving out hidden folders and installed dependencies."""
    found = []
    for directory, folders, names in os.walk(root):
        folders[:] = [
            f
            for f in folders
            if not f.startswith(".") and f not in ("node_modules", "vendor")
        ]
        base = Path(directory).relative_to(root).as_posix()
        for name in names:
            found.append(name if base == "." else f"{base}/{name}")
    return found


# The language family each build manifest builds, and that of each source
# file (``_programs``).
_MANIFEST_FAMILIES = {
    "package.json": "javascript",
    "composer.json": "php",
    "pom.xml": "jvm",
    "build.gradle": "jvm",
    "build.gradle.kts": "jvm",
    "go.mod": "go",
    "pyproject.toml": "python",
    "setup.py": "python",
    "requirements.txt": "python",
    "Cargo.toml": "rust",
    "Gemfile": "ruby",
}
_FILE_FAMILIES = {
    **dict.fromkeys(
        (
            ".js",
            ".jsx",
            ".mjs",
            ".cjs",
            ".ts",
            ".tsx",
            ".mts",
            ".cts",
            ".vue",
            ".svelte",
        ),
        "javascript",
    ),
    ".py": "python",
    ".go": "go",
    ".php": "php",
    **dict.fromkeys((".java", ".kt", ".kts", ".scala", ".groovy"), "jvm"),
    ".rs": "rust",
    ".rb": "ruby",
}


def _programs(root, sources=()):
    """file -> the program it is part of, for telling a request's program
    from a route's: its project (``_projects``), and where that directory
    holds build manifests of more than one language family (a browser
    front end's package.json beside a Python server's pyproject.toml), the
    family of the file too, since code of two languages runs in two
    programs. A file of no family the directory builds keeps the project.
    The keys are compared, never read as paths."""
    project = _projects(root, sources)
    families = {}
    # Resolution asks for the program of every candidate route's file once
    # per request: each file's answer is worked out once.
    known = {}

    def program(file):
        if file in known:
            return known[file]
        key = project(file)
        if key is not None:
            if key not in families:
                directory = root / PurePosixPath(key)
                families[key] = {
                    family
                    for manifest, family in _MANIFEST_FAMILIES.items()
                    if (directory / manifest).is_file()
                }
            own = _FILE_FAMILIES.get(PurePosixPath(file).suffix.lower())
            if len(families[key]) > 1 and own in families[key]:
                key = f"{key}#{own}"
        known[file] = key
        return key

    return program


def _projects(root, sources=()):
    """file -> the nearest directory above it with a build manifest (or a
    .csproj); None when there is none, or when it is a Go module holding
    more than one ``package main`` directory (several programs, so which
    one a file belongs to is not known). A Nest CLI workspace
    (``nest-cli.json``) declares where each of its applications and
    libraries lives; each of those roots is a project of its own even when
    the workspace shares one package.json."""
    cache = {}
    declared = _workspace_projects(root)
    programs = {
        PurePosixPath(c.file).parent
        for c, content, _ in sources
        if c.language == "go" and re.search(rb"^package main\b", content, re.M)
    }

    def several_programs(key, directory):
        if not (directory / "go.mod").is_file():
            return False
        base = PurePosixPath(key)
        inside = [p for p in programs if key == "." or p == base or base in p.parents]
        return len(inside) > 1

    known = {}

    def project(file):
        if file in known:
            return known[file]
        path = PurePosixPath(file).parent
        seen = []
        while True:
            key = path.as_posix()
            if key in cache:
                found = cache[key]
                break
            seen.append(key)
            directory = root / path
            if (
                key in declared
                or any((directory / m).is_file() for m in _MANIFESTS)
                or any(directory.glob("*.csproj"))
            ):
                found = None if several_programs(key, directory) else key
                break
            if path == path.parent:
                found = None
                break
            path = path.parent
        for key in seen:
            cache[key] = found
        known[file] = found
        return found

    return project


def _listen_sites(sources, scripts, go_listens, scope=None):
    """(file, port) of the listen calls with a fixed port: Go's (gofacts),
    and scripts' and Python programs' (listeners). Test sources are not
    programs. Within ``scope(file, language, tree, content)`` a port read
    from the environment (``process.env.PORT || 3000``,
    ``os.getenv("PORT", 8000)``) is what the deployments running the file
    set, else its fallback."""
    sites = [(file, listeners.address_port(address)) for file, _, address in go_listens]
    for coverage, content, tree in sources:
        script = (
            coverage.language in ("javascript", "typescript") and b"listen" in content
        )
        python = coverage.language == "python" and (
            b"port" in content or b"bind" in content
        )
        if not script and not python:
            continue
        folder = Folder(
            coverage.language,
            tree.root_node,
            content,
            None if scripts is None or python else scripts.externals(coverage.file),
        )

        def evaluate(node, folder=folder):
            value = folder.evaluate(node)
            return None if not value or PLACEHOLDER in value else value

        with (
            scope(coverage.file, coverage.language, tree, content)
            if scope is not None
            else contextlib.nullcontext()
        ):
            if script:
                sites += listeners.script_listens(
                    coverage.file, tree, content, evaluate
                )
            else:
                sites += listeners.python_listens(
                    coverage.file, tree, content, evaluate
                )
    return sites


def _node_package(root, file):
    """The nearest directory above ``file`` with a package.json, or None."""
    path = PurePosixPath(file).parent
    while True:
        if (root / path / "package.json").is_file():
            return path.as_posix()
        if path == path.parent:
            return None
        path = path.parent


def _package_dependencies(root, package):
    """Names of the dependencies a package.json lists, of every kind."""
    try:
        manifest = json.loads(
            (root / (package or ".") / "package.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return frozenset()
    if not isinstance(manifest, dict):
        return frozenset()
    names = set()
    for kind in ("dependencies", "devDependencies", "peerDependencies"):
        found = manifest.get(kind)
        if isinstance(found, dict):
            names.update(found)
    return frozenset(names)


_MODULE_SUFFIXES = ("", ".js", ".ts", ".mjs", ".cjs", ".jsx", ".tsx")


def _follow_resolver_maps(root, sources, references, repo_url, definitions):
    """Root fields of the modules that resolver map keys name (``{Query}``
    bound to ``require('./query')`` or an import of it). Only relative
    modules found in the repository are followed; any other is unread."""
    by_file = {
        coverage.file: (coverage, content, tree) for coverage, content, tree in sources
    }
    resolvers, unread = [], []
    for reference in references:
        target = None
        if reference.module.startswith("."):
            base = PurePosixPath(reference.file).parent / reference.module
            candidates = [f"{base}{suffix}" for suffix in _MODULE_SUFFIXES] + [
                f"{base}/index{suffix}" for suffix in _MODULE_SUFFIXES[1:]
            ]
            for candidate in candidates:
                normalized = posixpath.normpath(candidate)
                if normalized in by_file:
                    target = by_file[normalized]
                    break
        if target is None:
            unread.append(
                Unread(
                    reference.file,
                    reference.line,
                    "graphql",
                    "resolver_map_not_literal",
                )
            )
            continue
        coverage, content, tree = target
        found = follow_reference(
            reference,
            tree,
            content,
            repo_url,
            coverage.file,
            definitions,
            coverage.language,
        )
        resolvers.extend(found[0])
        unread.extend(found[1])
    return resolvers, unread


def _typed_python_routers(references, sources):
    """{file: typed_python_routers of the file} for the Python files the
    scip-python index covers whose routers it types."""
    found = {}
    for coverage, content, tree in sources:
        if coverage.language != "python" or not references.covers(coverage.file):
            continue
        typed = typed_python_routers(
            tree,
            content,
            functools.partial(references.symbols, coverage.file),
        )
        if typed:
            found[coverage.file] = typed
    return found


def _python_mounts(sources, typed=None, scope=None):
    """{file: {router name: full prefixes}} of Python routers mounted in
    other routers (``include_router``, ``register_blueprint``), and
    {(file, router name): (framework, full prefixes)} of every Python
    router, for decorators whose receiver the index resolves to a router
    another module defines (``_python_router_resolver``)."""
    found = {}
    for coverage, content, tree in sources:
        if coverage.language != "python":
            continue
        with (
            scope(coverage.file, coverage.language, tree, content)
            if scope is not None
            else contextlib.nullcontext()
        ):
            found[coverage.file] = python_routers(
                tree, content, (typed or {}).get(coverage.file)
            )
    trees = {
        coverage.file: (tree, content)
        for coverage, content, tree in sources
        if coverage.language == "python"
    }

    mounts = {}
    if any(m for _, m, _ in found.values()):
        for (file, name), prefixes in compose_python_prefixes(
            found, python_module_listers(trees, found)
        ).items():
            mounts.setdefault(file, {})[name] = prefixes
    routers = {
        (file, name): (framework, mounts.get(file, {}).get(name, [own]))
        for file, (named, _, _) in found.items()
        for name, (framework, own) in named.items()
    }
    # Routers reaching a function as an argument (``setup_routes(app)``).
    parameters = {}
    if found:
        held = python_router_parameters(trees, found, routers)
        for (file, function, parameter), values in held.items():
            parameters.setdefault(file, {})[(function, parameter)] = values
    return mounts, routers, parameters


# Registration methods of JavaScript router libraries, by the SCIP symbol
# the index gives the called name: (pattern, framework, kind). ``route``
# is an Express route chain (``router.route(path).get(h)``). The method is
# the symbol's last name.
_SCRIPT_ROUTE_METHODS = (
    (
        re.compile(
            r"^scip-typescript npm @types/express-serve-static-core \S+ "
            r"`index\.d\.ts`/(?:IRouter|Application|Router|Express)#"
            r"(get|post|put|patch|delete|options|head|all)\.$"
        ),
        "express",
    ),
    (
        re.compile(
            r"^scip-typescript npm @types/express-serve-static-core \S+ "
            r"`index\.d\.ts`/IRoute#(get|post|put|patch|delete|options|head|all)\.$"
        ),
        "express-route",
    ),
    (
        re.compile(
            r"^scip-typescript npm (?:@types/koa-router|@types/koa__router|"
            r"koa-router|@koa/router) \S+ \S*Router(?:Implementation)?#"
            r"(get|post|put|patch|delete|del|options|head|all)\(\)\.$"
        ),
        "koa-router",
    ),
    (
        re.compile(
            r"^scip-typescript npm hono \S+ \S*`hono-base\.d\.ts`/Hono#"
            r"(get|post|put|patch|delete|options|all)\.$"
        ),
        "hono",
    ),
    # @hono/zod-openapi: ``app.openapi(route, handler)`` registers a route
    # object made with ``createRoute({method, path, ...})``.
    (
        re.compile(
            r"^scip-typescript npm @hono/zod-openapi \S+ \S*OpenAPIHono#(openapi)\.$"
        ),
        "hono",
    ),
)
# @koa/router 13 and later ship their own types: ``Router`` is a constant
# typed by a construct signature (the index names the constant) over the
# class ``RouterImplementation``, which holds the methods.
_SCRIPT_ROUTER_CONSTRUCTORS = re.compile(
    r"^scip-typescript npm (?:(?:(?:@types/koa-router|@types/koa__router|koa-router|"
    r"@koa/router) \S+ \S*Router|hono \S+ \S*Hono|@hono/zod-openapi \S+ "
    r"\S*OpenAPIHono)#`<constructor>`\(\)\."
    r"|@koa/router \S+ \S*/Router\.)$"
)
# Methods that mount one router under a path in another, besides ``use``:
# Hono's ``app.route(path, subApp)``.
_SCRIPT_MOUNT_METHODS = re.compile(
    r"^scip-typescript npm (?:hono \S+ \S*`hono-base\.d\.ts`/Hono|"
    r"@hono/zod-openapi \S+ \S*OpenAPIHono)#route\(\)\.$"
)


def _script_route_resolver(references):
    """``route_of(file, name node)``: (framework, HTTP method) when the
    SCIP index resolves the called name to a registration method of a
    router library (``_SCRIPT_ROUTE_METHODS``), else None. The receiver's
    type is the compiler's answer, so a router passed in from another
    module, or a chain on one, is known by what it is."""

    def route_of(file, name):
        if name is None or not references.covers(file):
            return None
        found = set()
        for symbol in references.symbols(
            file, name.start_point.row + 1, name.start_point.column
        ):
            for pattern, framework in _SCRIPT_ROUTE_METHODS:
                match = pattern.match(symbol)
                if match:
                    verb = match.group(1)
                    found.add(
                        (
                            framework,
                            (
                                ROUTE_OBJECT
                                if verb == "openapi"
                                else (
                                    ANY_METHOD
                                    if verb == "all"
                                    else "DELETE" if verb == "del" else verb.upper()
                                )
                            ),
                        )
                    )
        return found.pop() if len(found) == 1 else None

    return route_of


def _with_access_paths(route_of, library_calls):
    """``route_of`` that, where the index resolves nothing, takes a call
    Jelly's access paths match as a route method (messaging.
    JS_CLIENT_PATTERNS ``http-route``): (framework, HTTP method,
    "access-path")."""

    def resolved(file, name):
        found = route_of(file, name)
        if found is not None or name is None:
            return found
        member = name.parent
        call = member.parent if member is not None else None
        if call is None or call.type != "call_expression":
            return None
        client, kind = library_calls.get(file, {}).get(
            (
                call.start_point.row,
                call.start_point.column,
                call.end_point.row,
                call.end_point.column,
            ),
            (None, None),
        )
        if client != "http-route":
            return None
        framework, verb = kind.split(":")
        return (
            framework,
            ANY_METHOD if verb == "all" else verb.upper(),
            "access-path",
        )

    return resolved


# Request methods of HTTP client libraries, by the SCIP symbol the index
# gives the called name: module functions and the methods of their client
# objects.
_CLIENT_METHODS = (
    (
        re.compile(
            r"^scip-python python requests \S+ `requests\.(?:api|sessions)`/"
            r"(?:Session#)?(?:get|post|put|patch|delete|head|options|request)\(\)\.$"
        ),
        "requests",
    ),
    (
        re.compile(
            r"^scip-python python httpx \S+ `httpx\._(?:api|client)`/"
            r"(?:(?:Async)?Client#)?(?:get|post|put|patch|delete|head|options|request)"
            r"\(\)\.$"
        ),
        "httpx",
    ),
    (
        re.compile(
            r"^scip-python python aiohttp \S+ `aiohttp\.client`/ClientSession#"
            r"(?:get|post|put|patch|delete|head|options|request)\(\)\.$"
        ),
        "aiohttp",
    ),
    (
        re.compile(
            # A method of the class or interface (``get().``), or a
            # property holding a function (``get.``).
            r"^scip-typescript npm axios \S+ \S*(?:Axios|AxiosInstance)#"
            r"(?:get|post|put|patch|delete|head|options)(?:\(\))?\.$"
        ),
        "axios",
    ),
    (
        # openapi-fetch's client: one method per HTTP method, in upper case.
        re.compile(
            r"^scip-typescript npm openapi-fetch \S+ \S*Client#"
            r"(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS|TRACE)\.$"
        ),
        "openapi-fetch",
    ),
)


def _named_route_requests(routes, requests):
    """Requests whose URL was built from a route's name (``ROUTE_NAME``,
    ``_UrlBuilderCalls``), with the name replaced by the path of the one
    route registered under it, else by unknown text."""
    paths = {}
    for route in routes:
        if route.registered_name is not None:
            paths.setdefault(route.registered_name, set()).add(route.path)
    named = re.compile(f"{ROUTE_NAME}([^{ROUTE_NAME}]*){ROUTE_NAME}")

    def path_of(match):
        found = paths.get(match.group(1), ())
        return next(iter(found)) if len(found) == 1 else PLACEHOLDER

    return [
        (
            dataclasses.replace(request, url=named.sub(path_of, request.url))
            if ROUTE_NAME in request.url
            else request
        )
        for request in requests
    ]


class _UrlBuilderCalls:
    """The route names a file's calls of web framework URL builders are
    given (``contributions.URL_BUILDERS``), for the folder
    (``folding.url_builders``): the called name is known by the symbol the
    SCIP index resolves it to."""

    def __init__(self, references, file, builders):
        self.references, self.file, self.builders = references, file, builders

    def value(self, node, folder):
        function = node.child_by_field_name("function")
        if function is None:
            return None
        if function.type in ("attribute", "member_expression"):
            name = function.child_by_field_name(
                "attribute" if function.type == "attribute" else "property"
            )
        elif function.type == "identifier":
            name = function
        else:
            return None
        if name is None:
            return None
        symbols = self.references.symbols(
            self.file, name.start_point.row + 1, name.start_point.column
        )
        builder = next(
            (b for b in self.builders for s in symbols if b.symbol.match(s)), None
        )
        arguments = node.child_by_field_name("arguments")
        if builder is None or arguments is None:
            return None
        positional, given = [], None
        for argument in arguments.named_children:
            if argument.type == "keyword_argument":
                key = argument.child_by_field_name("name")
                if (
                    builder.keyword is not None
                    and key is not None
                    and key.text.decode("utf-8", "replace") == builder.keyword
                ):
                    given = argument.child_by_field_name("value")
            elif argument.type != "comment":
                positional.append(argument)
        if given is None and builder.argument < len(positional):
            given = positional[builder.argument]
        if given is None:
            return None
        route_name = folder.evaluate(given)
        if not route_name or PLACEHOLDER in route_name:
            return None
        return ROUTE_NAME + route_name + ROUTE_NAME


def _factory_name(name):
    """The name of the function called for the object whose method ``name``
    is (``request`` in ``request(app).get``), else None."""
    member = name.parent
    if member is None or member.type not in ("member_expression", "attribute"):
        return None
    made = member.child_by_field_name("object")
    if made is None or made.type not in ("call_expression", "call"):
        return None
    function = made.child_by_field_name("function")
    if function is not None and function.type in ("member_expression", "attribute"):
        function = function.child_by_field_name(
            "property" if function.type == "member_expression" else "attribute"
        )
    if function is None or function.type not in ("identifier", "property_identifier"):
        return None
    return function


def _client_resolver(references):
    """``client_of(file, name node)``: the HTTP client library whose
    request method the SCIP index resolves the called name to
    (``_CLIENT_METHODS``, and the methods framework plugins contribute,
    ``contributions.SCRIPT_CLIENT_METHODS`` and ``CLIENT_METHODS``), else
    None. The client object is known by its type, wherever it was made."""
    methods = _CLIENT_METHODS + tuple(
        (m.symbol, m.client) for m in (*script_client_methods(), *client_methods())
    )
    factories = tuple(
        (m.factory, m.client) for m in client_methods() if m.factory is not None
    )

    def client_of(file, name):
        if name is None or not references.covers(file):
            return None
        found = {
            client
            for symbol in references.symbols(
                file, name.start_point.row + 1, name.start_point.column
            )
            for pattern, client in methods
            if pattern.match(symbol)
        }
        made = _factory_name(name)
        if not found and factories and made is not None:
            # A method called on what a client factory returns
            # (``request(app).get(url)``), where the index does not resolve
            # the method itself (its types live in a package not installed).
            found = {
                client
                for symbol in references.symbols(
                    file, made.start_point.row + 1, made.start_point.column
                )
                for pattern, client in factories
                if pattern.match(symbol)
            }
        return found.pop() if len(found) == 1 else None

    return client_of


def _script_router_constructor(references, file):
    """``is_router(value)``: whether the index resolves ``value`` (``new
    Router()``) to a router constructor (``_SCRIPT_ROUTER_CONSTRUCTORS``)."""
    framework_of = _script_router_framework(references, file)
    return lambda value: framework_of(value) is not None


def _script_router_framework(references, file):
    """``framework_of(value)``: the router library ("koa-router", "hono")
    whose constructor the index resolves ``value`` (``new Router()``, or a
    chain of calls on it) to, or None."""

    def framework_of(value):
        # A chain of calls on a new router is the router: Hono's
        # ``new Hono().basePath("/api")`` and route methods return the app.
        while (
            value.type == "call_expression"
            and value.child_by_field_name("function") is not None
            and value.child_by_field_name("function").type == "member_expression"
        ):
            value = value.child_by_field_name("function").child_by_field_name("object")
        if value.type != "new_expression" or not references.covers(file):
            return None
        constructor = value.child_by_field_name("constructor")
        if constructor is None:
            return None
        if constructor.type == "member_expression":
            constructor = constructor.child_by_field_name("property")
        found = {
            (
                "hono"
                if symbol.startswith(
                    ("scip-typescript npm hono ", "scip-typescript npm @hono/")
                )
                else "koa-router"
            )
            for symbol in references.symbols(
                file, constructor.start_point.row + 1, constructor.start_point.column
            )
            if _SCRIPT_ROUTER_CONSTRUCTORS.match(symbol)
        }
        return found.pop() if len(found) == 1 else None

    return framework_of


def _script_mount_method(references, file):
    """``is_mount(property node)``: whether the index resolves a called
    name to a method that mounts a router under a path (``_SCRIPT_MOUNT_METHODS``)."""

    def is_mount(name):
        return references.covers(file) and any(
            _SCRIPT_MOUNT_METHODS.match(symbol)
            for symbol in references.symbols(
                file, name.start_point.row + 1, name.start_point.column
            )
        )

    return is_mount


def _trpc_reader(root, sources):
    """The tRPC routers and clients of the JavaScript and TypeScript
    sources, with relative and tsconfig ``paths`` imports resolved."""
    from ..data_contracts.tables import (
        read_tsconfig_paths,
        resolve_script_alias,
        resolve_script_module,
    )

    scripts = [
        (c.file, content, tree)
        for c, content, tree in sources
        if c.language in ("javascript", "typescript")
    ]
    files = {file for file, _, _ in scripts}
    configs, seen = {}, set()
    for file in files:
        for directory in PurePosixPath(file).parents:
            key = "" if directory.as_posix() == "." else directory.as_posix()
            if key in seen:
                break
            seen.add(key)
            path = root / key / "tsconfig.json"
            if path.is_file():
                found = read_tsconfig_paths(
                    f"{key}/tsconfig.json" if key else "tsconfig.json",
                    path.read_bytes(),
                )
                if found is not None:
                    configs[key] = found

    def resolve(file, specifier):
        return resolve_script_module(file, specifier, files) or (
            resolve_script_alias(file, specifier, files, configs) if configs else None
        )

    return trpc_contracts.Trpc(root, scripts, resolve)


def _indexed_handlers(routes, references, assigned=None, definitions=()):
    """``routes`` with the handler and middleware written as names their
    file does not declare (an imported controller's ``users.create``, an
    imported ``auth`` check) resolved to the declarations the SCIP index
    resolves those references to, where it resolves one. Which declaration
    a name is, through imports and re-exports, is the index's answer.

    A member another file declares by assignment (CommonJS ``exports.create
    = ...``), which an index may name only as a local, is the function
    declared on the line the TypeScript compiler gives for it (``assigned``,
    ``ts_facts.TsFacts.assigned``), else handled by that file."""
    functions = defaultdict(list)
    for d in definitions:
        if d.kind in ("Function", "Method"):
            functions[(d.file, d.line)].append(d.id)
    # Each class's methods, by (class id, method name).
    classes = {(d.file, d.symbol): d.id for d in definitions if d.kind == "Class"}
    members = {
        (classes[(d.file, owner)], member): d.id
        for d in definitions
        if d.kind == "Method"
        for owner, _, member in [d.symbol.rpartition(".")]
        if (d.file, owner) in classes
    }
    classes = set(classes.values())

    def declared(route, written):
        """(declaration id, None) the name resolves to, else (None, the one
        other file the index defines it in), else (None, None)."""
        line, column, name, start, end, *elsewhere = written
        # A name written in another file than the route's (middleware a
        # module applies to routes) is resolved where it is written; a
        # class there runs the member given after the file.
        file = elsewhere[0] if elsewhere else route.file
        found = _declared(file, line, column, name)
        if len(elsewhere) > 1 and found[0] in classes:
            found = (members.get((found[0], elsewhere[1])), None)
        if found != (None, None) or assigned is None:
            return found
        target = assigned.get(file, {}).get((start, end))
        if target is None:
            return None, None
        ids = functions.get(target, [])
        return (ids[0], None) if len(ids) == 1 else (None, target[0])

    def _declared(file, line, column, name):
        sites, seen = [(file, line, column)], set()
        # An index may define the name where it is exported rather than
        # declared (``module.exports = { create }``, ``export { create }``):
        # the name written there refers on to the declaration.
        for _ in range(3):
            found = {}
            for site in sites:
                seen.add(site)
                for d in references.declarations(*site, name) or ():
                    found[d.id] = d
            if found:
                return (next(iter(found)) if len(found) == 1 else None), None
            reached = [
                s
                for site in sites
                for s in references.definition_sites(*site) or ()
                if s not in seen
            ]
            if not reached:
                break
            sites = reached
        files = {site[0] for site in seen} - {file}
        return None, (files.pop() if len(files) == 1 else None)

    resolved = []
    for route in routes:
        if route.handler_written is None and not route.middleware_written:
            resolved.append(route)
            continue
        handler, handler_file = route.handler_id, None
        if handler is None and route.handler_written is not None:
            handler, handler_file = declared(route, route.handler_written)
        middleware = list(route.middleware)
        for written in route.middleware_written:
            found = declared(route, written)[0]
            if found is not None and found != handler and found not in middleware:
                middleware.append(found)
        resolved.append(
            dataclasses.replace(
                route,
                handler_id=handler,
                handler_file=handler_file,
                middleware=tuple(middleware),
                handler_written=None,
                middleware_written=(),
            )
        )
    return resolved


def _python_router_resolver(references, routers):
    """``resolve(file, receiver)`` for Python route decorators whose
    receiver is not a router bound in their own file: the (framework, full
    prefixes) of the router the scip-python index defines the receiver
    name as (``bp`` imported from the package that makes the Blueprint),
    else None. Which object a name is, through imports and re-exports, is
    the index's answer, not a rule over the file's imports."""

    def resolve(file, receiver):
        if receiver.type != "identifier" or not references.covers(file):
            return None
        sites = references.definition_sites(
            file, receiver.start_point.row + 1, receiver.start_point.column
        )
        found = set()
        for defined_in, line, column in sites or ():
            text = references.lines.get(defined_in, line)
            match = re.match(rb"[A-Za-z_][A-Za-z0-9_]*", text[column:])
            router = routers.get((defined_in, (match or [b""])[0].decode()))
            if router is not None:
                found.add((router[0], tuple(router[1])))
        if len(found) != 1:
            return None
        framework, prefixes = found.pop()
        return framework, list(prefixes)

    return resolve


def _composer_framework(root, file, cache):
    """("laravel" | "lumen" | None, project directory) of the nearest
    composer.json above ``file``."""
    path = PurePosixPath(file).parent
    while True:
        key = path.as_posix()
        if key in cache:
            return cache[key]
        manifest = root / path / "composer.json"
        if manifest.is_file():
            try:
                data = json.loads(manifest.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {}
            required = data.get("require") if isinstance(data, dict) else None
            required = required if isinstance(required, dict) else {}
            framework = (
                "lumen"
                if "laravel/lumen-framework" in required
                else "laravel"
                if "laravel/framework" in required
                else None
            )
            directory = "" if key == "." else key
            cache[key] = (framework, directory)
            return cache[key]
        if path == path.parent:
            cache[key] = (None, "")
            return cache[key]
        path = path.parent


def _symfony_scoped_clients(root, project, cache):
    """{argument name: literal base URI, else ""} of the scoped HTTP clients
    ``framework.http_client.scoped_clients`` declares in the project's
    ``config/packages/*.yaml``."""
    if project in cache:
        return cache[project]
    found = cache[project] = {}
    try:
        import yaml
    except ImportError:  # pyyaml comes with the languages extra
        return found
    directory = root / project / "config" / "packages"
    for path in sorted(directory.glob("*.y*ml")) if directory.is_dir() else ():
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, yaml.YAMLError, ValueError):
            continue
        framework = data.get("framework") if isinstance(data, dict) else None
        client = framework.get("http_client") if isinstance(framework, dict) else None
        scoped = client.get("scoped_clients") if isinstance(client, dict) else None
        for name, options in scoped.items() if isinstance(scoped, dict) else ():
            base = options.get("base_uri") if isinstance(options, dict) else None
            # A parameter or %env(...)% in the base is unknown text.
            found[symfony_argument_name(str(name))] = (
                re.sub(r"%[^%\s]+%", PLACEHOLDER, base)
                if isinstance(base, str)
                else PLACEHOLDER
                if base is not None
                else ""
            )
    return found


def _go_modules(root, sources):
    """The directories of the go.mod files above the Go sources, sorted.
    Several modules may declare the same path (examples each named
    ``main``): each is its own module."""
    found = set()
    directories = {
        PurePosixPath(c.file).parent for c, _, _ in sources if c.language == "go"
    }
    for directory in directories:
        for path in (directory, *directory.parents):
            manifest = root / path / "go.mod"
            if not manifest.is_file():
                continue
            try:
                head = manifest.read_text(encoding="utf-8", errors="replace")
            except OSError:
                break
            if re.search(r"^module\s+(\S+)", head, re.MULTILINE):
                found.add("" if path.as_posix() == "." else path.as_posix())
            break
    return sorted(found)


# The languages each contract family has a reader for in this tool, by
# (edge family, protocol). A language of the repository outside a family's
# set is stated as not linked, so that the sites found for a family are not
# taken as all of them.
_WEB_LANGUAGES = frozenset(
    {"python", "javascript", "typescript", "go", "java", "csharp", "php"}
)
_MESSAGING_LANGUAGES = frozenset({"java", "python", "go", "javascript", "typescript"})
CONTRACT_READERS = {
    ("HANDLES", "http"): _WEB_LANGUAGES,
    ("REQUESTS", "http"): _WEB_LANGUAGES,
    ("HANDLES", "grpc"): frozenset(grpc_contracts.SERVER_LANGUAGES),
    ("REQUESTS", "grpc"): frozenset(grpc_contracts.CALL_LANGUAGES),
    ("HANDLES", "graphql"): frozenset({"javascript", "typescript", "python"}),
    ("REQUESTS", "graphql"): frozenset({"javascript", "typescript"}),
    ("PUBLISHES", "messaging"): _MESSAGING_LANGUAGES,
    ("CONSUMES", "messaging"): _MESSAGING_LANGUAGES,
}
_RESOLVER = f"service-contracts@{__version__}"


# Unread GraphQL sites of client operations; the others are of servers.
_GRAPHQL_CLIENT_UNREAD = frozenset({"operation_not_parsed", "client_fragment_root"})
# The edge family of an unread messaging site by its role; a role naming no
# direction (a file the Go type checker could not check) counts for both.
_MESSAGING_UNREAD = {
    "publish": ("PUBLISHES",),
    "consume": ("CONSUMES",),
    "subscribe": ("CONSUMES",),
}


# Requests whose URL fixes no path to match: built whole at run time.
_NO_PATH_REASONS = frozenset({"no_literal_path", "no_host", "base_not_separated"})


def contract_coverage(repo_url, languages, coverage, sites, unread=None):
    """One EdgeCoverage node per (edge family, protocol, language of the
    repository's source files), in the shape the call and import coverage
    shares. Every contract site rule of this tool is pattern_matched: the
    engine's own readers find the sites, and a reader counts only the sites
    it recognises, so a family is never ``linked`` or ``no_sites`` here. It
    is ``not_linked`` with reason ``parser_rules`` when this tool reads the
    family in that language (``sites`` may be 0), and with reason
    ``not_supported`` when it has no reader; ``files_linked`` is 0.
    ``resolver``; ``files`` (``languages``, from ``source_languages``);
    ``sites``, and for REQUESTS how many were ``linked``, ``ambiguous`` and
    ``unresolved``, and of those unresolved how many fix no path
    (``no_path``) or go to an outside host (``external``); ``unread`` and ``files_unread``, the sites the readers
    saw but could not read (a path, destination or field that is not a
    literal, a handler without its declaration, ...), and the files holding
    them. Calls no reader recognises are in neither count. ``sites`` maps
    each (family, protocol) to (file, resolution status or None) per site;
    ``unread`` maps each (family, protocol) to the file of each unread
    site."""
    language_of = {item.file: item.language for item in coverage}
    nodes = []
    for family, protocol in sorted(CONTRACT_READERS):
        counts = {}
        for site in sites.get((family, protocol), ()):
            file, status = site[:2]
            found = counts.setdefault(language_of.get(file), {})
            found["sites"] = found.get("sites", 0) + 1
            if status is not None:
                found[status] = found.get(status, 0) + 1
            reason = site[2] if len(site) > 2 else None
            if reason in _NO_PATH_REASONS:
                found["no_path"] = found.get("no_path", 0) + 1
            elif reason == "external_host":
                found["external"] = found.get("external", 0) + 1
        missed = {}
        for file in (unread or {}).get((family, protocol), ()):
            files = missed.setdefault(language_of.get(file), {})
            files[file] = files.get(file, 0) + 1
        for language in sorted(languages):
            read = language in CONTRACT_READERS[(family, protocol)]
            found = counts.get(language, {})
            not_read = missed.get(language, {})
            reason = "parser_rules" if read else "not_supported"
            nodes.append(
                NodeData(
                    ["EdgeCoverage"],
                    {
                        "qualified_name": (
                            f"{repo_url}::edge-coverage::{family}::{protocol}::"
                            f"{language}"
                        ),
                        "repo_url": repo_url,
                        "name": f"{family} {protocol} {language}",
                        "family": family,
                        "protocol": protocol,
                        "language": language,
                        "status": "not_linked",
                        "reason": reason,
                        "resolver": [_RESOLVER] if read else [],
                        "files": languages[language],
                        "files_linked": 0,
                        "sites": found.get("sites", 0),
                        "unread": sum(not_read.values()),
                        "files_unread": len(not_read),
                        **(
                            {
                                key: found.get(key, 0)
                                for key in (
                                    "linked",
                                    "ambiguous",
                                    "unresolved",
                                    "no_path",
                                    "external",
                                )
                            }
                            if family == "REQUESTS"
                            else {}
                        ),
                    },
                )
            )
    return nodes


# Imports of a Go file whose HTTP handlers may decode or encode payloads
# (go_payloads).
_GO_HTTP_PAYLOAD_IMPORTS = (
    b'"encoding/json"',
    b'"github.com/gin-gonic/gin"',
    b'"github.com/labstack/echo',
    b'"github.com/gofiber/fiber',
    b'"github.com/go-chi/render"',
)


def _go_calls_of(indexed, file, function_files, function):
    """The calls of the Go function node ``function``: of the file it is
    declared in (a constructor a field read folds through), else ``file``."""
    return indexed.calls(function_files.get(function.id, file), function)


def _go_messaging_facts(root, sources):
    """({file: (calls, literals, reason)}, GOPATH-era packages, {file:
    calls}, (GoRoutes, unread), {file: GoPasses}, Fiber c.Next() operands,
    GoStructs, GoProtoFiles) from the Go type checker: the
    first for the Go sources that import a broker client, the third for
    those whose HTTP handlers may carry payloads
    (``_GO_HTTP_PAYLOAD_IMPORTS``), the fourth the routes of gin, Echo, chi
    and Fiber routers (``go_routes``), then the values each file passes to
    its own helpers, the parameters Fiber's c.Next() is called on, the
    module's struct types, and the protoc-gen-go files' descriptors and Go
    types;
    reason is
    why a file was not, or only partly, checked. go_facts downloads each module's dependencies
    first; without the Go toolchain it raises GoMissing."""
    files = [
        c.file
        for c, content, _ in sources
        if c.language == "go" and c.file.endswith(".go") and go_broker_file(content)
    ]
    handlers = [
        c.file
        for c, content, _ in sources
        if c.language == "go"
        and c.file.endswith(".go")
        and any(
            marker in content
            for marker in _GO_HTTP_PAYLOAD_IMPORTS
            + tuple(
                f'"{prefix}'.encode()
                for bodies in go_handler_bodies()
                for prefix in bodies.imports
            )
        )
    ]
    # Routes: every Go file when one imports a router package, since a
    # router travels through the module's own functions and fields.
    routing = [
        c.file
        for c, content, _ in sources
        if c.language == "go" and c.file.endswith(".go")
    ]
    routers = [
        c.file
        for c, content, _ in sources
        if c.language == "go"
        and (
            go_modules.imported(content, go_routes_module.router_packages())
            or go_modules.imported(content, go_routes_module.API_PACKAGES)
        )
    ]
    # Or a type of the module serving HTTP itself (a ServeHTTP method),
    # which may be a router the module writes.
    serving = any(
        c.language == "go" and b"ServeHTTP(" in content and b'"net/http"' in content
        for c, content, _ in sources
    )
    if not routers and not serving:
        routing = []
    # Files registering net/http handlers: the type checker says which
    # module function each registration runs (mux_handlers below).
    muxing = [
        c.file
        for c, content, _ in sources
        if c.language == "go"
        and c.file.endswith(".go")
        and b'"net/http"' in content
        and (b".HandleFunc(" in content or b".Handle(" in content)
    ]
    # protoc-gen-go output: its TypeBuilder names the Go type of each
    # message and enum of the .proto file.
    generated = [
        c.file
        for c, content, _ in sources
        if c.language == "go"
        and c.file.endswith(".go")
        and b"protoimpl.TypeBuilder" in content
    ]
    # Environment lookups (os.Getenv): the type checker says which
    # function a call names and folds its argument.
    environment = [
        c.file
        for c, content, _ in sources
        if c.language == "go"
        and c.file.endswith(".go")
        and (
            b"Getenv" in content
            or b"LookupEnv" in content
            or b"EnvVar" in content
            or b"Environ()" in content
        )
    ]
    # JSON-RPC clients (sourcegraph/jsonrpc2).
    jsonrpc = [
        c.file
        for c, content, _ in sources
        if c.language == "go"
        and c.file.endswith(".go")
        and f'"{jsonrpc_contracts.GO_PACKAGE}"'.encode() in content
    ]
    # Programs listening on an address (net/http, net): the type checker
    # says which function a call names and folds the address.
    listening = [
        c.file
        for c, content, _ in sources
        if c.language == "go"
        and c.file.endswith(".go")
        and (b"Listen" in content or b"http.Server{" in content)
    ]
    # Datastore clients (go-redis): every file of a module that requires
    # one, since a client travels through the module's fields and
    # parameters into files that do not import it.
    datastore_modules = []
    # Kubernetes metadata and conditions: every file of a module that
    # requires apimachinery, since an object travels through the module's
    # own functions into files that import nothing of it.
    kubernetes_modules = []
    for directory in _go_modules(root, sources):
        try:
            text = (root / directory / "go.mod").read_text(
                encoding="utf-8", errors="replace"
            )
        except OSError:
            continue
        if datastores.go_module_uses_datastore(text):
            datastore_modules.append(directory)
        if "k8s.io/apimachinery" in text:
            kubernetes_modules.append(directory)
    datastore_files = [
        c.file
        for c, _, _ in sources
        if c.language == "go"
        and c.file.endswith(".go")
        and any(
            not directory or c.file.startswith(directory + "/")
            for directory in datastore_modules
        )
    ]
    kubernetes_files = [
        c.file
        for c, _, _ in sources
        if c.language == "go"
        and c.file.endswith(".go")
        and any(
            not directory or c.file.startswith(directory + "/")
            for directory in kubernetes_modules
        )
    ]
    if (
        not files
        and not kubernetes_files
        and not handlers
        and not routing
        and not muxing
        and not generated
        and not environment
        and not datastore_files
        and not jsonrpc
        and not listening
    ):
        return (
            {},
            {},
            {},
            ([], [], {}),
            {},
            set(),
            (),
            (),
            [],
            ([], []),
            [],
            ([], []),
            [],
            [],
            ([], [], [], [], [], []),
            {},
            {},
            {},
        )
    facts = go_facts.collect(
        root,
        sorted(
            {
                *files,
                *handlers,
                *routing,
                *muxing,
                *generated,
                *environment,
                *datastore_files,
                *jsonrpc,
                *kubernetes_files,
                *listening,
            }
        ),
        list(_go_modules(root, sources)),
    )
    jsonrpc_files = set(jsonrpc)
    calls, literals = defaultdict(list), defaultdict(list)
    for call in facts.calls:
        calls[call.file].append(call)
    for literal in facts.literals:
        literals[literal.file].append(literal)
    found = {}
    for file in files:
        if file in facts.uncovered:
            reason = "not_type_checked"
        elif file in facts.partial:
            reason = "partly_type_checked"
        else:
            reason = None
        found[file] = (calls[file], literals[file], reason, facts.constant_methods)
    handler_calls = {file: calls[file] for file in handlers}
    routes = go_routes_module.GoRouters(facts).routes() if routing else ([], [])
    # A file importing a router package that the type checker could not
    # read: its routes, if any, are not known.
    routes[1].extend(
        (file, 1, f"not_type_checked:{facts.uncovered[file]}")
        for file in routers
        if file in facts.uncovered
    )
    # net/http ServeMux registrations: the module function the type checker
    # says the handler argument runs, the one it names or calls, or the one
    # an adapter or middleware call is given as a value
    # (ToHTTPHandler(deps, api.HandleListTags)), by the call's position.
    mux_handlers = {
        (call.file, call.line, call.column): ref
        for call in facts.calls
        if call.receiver == ("net/http", "ServeMux")
        and call.method in ("Handle", "HandleFunc")
        and len(call.functions) > 1
        and (ref := call.functions[1] or call.wrapped[1]) is not None
    }
    routes = (*routes, mux_handlers)
    passes = defaultdict(list)
    for item in facts.passes:
        passes[item.file].append(item)
    # The parameters (references) that Fiber's c.Next() is called on: the
    # handlers declaring them pass the request on (middleware).
    fiber_next = {
        call.operand
        for call in facts.calls
        if call.method == "Next"
        and call.receiver is not None
        and go_modules.nearest(_FIBER_PACKAGES, call.receiver[0]) is not None
        and call.receiver[1] == "Ctx"
        and call.operand is not None
        and call.operand[0] == "o"
    }
    return (
        found,
        go_facts.gopath_report(facts),
        handler_calls,
        routes,
        passes,
        fiber_next,
        facts.structs,
        facts.proto_files,
        environment_reads.go_reads(
            c
            for c in facts.calls
            if c.file in set(environment)
            or c.via
            # A table the environment is matched against is read anywhere.
            or (c.declared, c.method) == ("os", "Environ")
        )
        + environment_reads.go_sets(
            item for item in facts.literals if item.file in set(environment)
        )
        + environment_reads.go_library_reads(facts.library_env)
        + environment_reads.go_imported_library_reads(
            [
                (c.file, content)
                for c, content, _ in sources
                if c.language == "go"
                and c.file.endswith(".go")
                and not c.file.endswith("_test.go")
            ],
            facts.package_env,
        ),
        (
            datastores.go_uses(
                c for c in facts.calls if c.file in set(datastore_files)
            ),
            datastores.go_addresses(
                item for item in facts.literals if item.file in set(datastore_files)
            ),
        ),
        facts.config_reads,
        (
            jsonrpc_contracts.go_requests(
                c for c in facts.calls if c.file in jsonrpc_files
            ),
            [h for h in facts.jsonrpc_handles if h[0] in jsonrpc_files],
        ),
        [m for m in facts.metadata if m.file in set(kubernetes_files)],
        [item for item in facts.listens if item[0] in set(listening)],
        (
            facts.config_values,
            facts.constant_values,
            facts.env_values,
            facts.field_params,
            facts.constant_items,
            facts.method_returns,
        ),
        _go_argument_methods(facts),
        _go_dispatches(facts),
        _go_fills(facts),
    )


def _go_fills(facts):
    """{file: [(line, 0-based column, ((field reference, parameter
    reference or None, named type or None, declaration or None), ...))]} of
    the struct literals setting an interface field to their function's
    interface parameter or to a value of a named type."""
    found = defaultdict(list)
    for file, line, column, filled in facts.fills:
        found[file].append((line, column, filled))
    return dict(found)


def _go_dispatches(facts):
    """{(file, line) of an interface method: [(file, line) of each method of
    the module's types a call through it runs]}, as the type checker
    decides which types implement the interface."""
    found = defaultdict(list)
    for implements in facts.implementations:
        for method, target in implements.dispatches:
            if target[:2] not in found[method[:2]]:
                found[method[:2]].append(target[:2])
    return {method: sorted(targets) for method, targets in found.items()}


def _go_argument_methods(facts):
    """{(file, line, column 0-based) of a call: {argument index: {method:
    text}}} for the module's calls passing a value whose type has methods
    taking no arguments that return one constant string."""
    by_type = defaultdict(dict)
    for (package, name, method), value in facts.constant_methods.items():
        by_type[(package, name)][method] = value
    return {
        site: {
            index: by_type[named]
            for index, named in enumerate(types)
            if named is not None and named in by_type
        }
        for site, types in facts.argument_types.items()
    }


def _go_dynamic_callers(root, result):
    """{(file, line, column) of a Go function's name: [(file, line, column
    of "(")]} of the calls through interfaces and function values the
    pinned call graph analyses find reaching it (``go_callgraph``), over
    the analyzed Go packages; a tool it cannot have is an error."""
    callers = defaultdict(set)
    # One site of generic code calls once per instantiation: one caller.
    for call in go_callgraph.analyzed_calls(result, root)[0]:
        callers[(call.callee_file, call.callee_line, call.callee_column)].add(
            (call.file, call.line, call.lparen)
        )
    return {callee: sorted(sites) for callee, sites in callers.items()}


_FIBER_PACKAGES = ("github.com/gofiber/fiber/v2", "github.com/gofiber/fiber/v3")


def _fiber_endpoint(candidates, fiber_next, declarations, definitions):
    """The (function reference, literal reference) of the handler Fiber
    ends a route's chain with: the first, in run order, that never calls
    c.Next() on its context. A func literal, function or method value
    passes the request on when c.Next() is called on its own parameter or
    inside its declaration; a factory call (Protected()) is known to give
    middleware only when c.Next() is called inside it, since the handler
    it returns may be a library's (limiter.New). None when a handler before
    the endpoint is not known either way: a library's, not one
    declaration, or a factory without c.Next()."""
    for function, literal, factory in candidates:
        if literal is not None:
            passes_on = literal in fiber_next
        elif function is not None:
            ids = declarations.get(function[1:3], [])
            if len(ids) != 1 or ids[0] not in definitions:
                return None
            found = definitions[ids[0]]
            passes_on = any(
                ref[1] == found.file and found.line <= ref[2] <= found.end_line
                for ref in fiber_next
            )
            if factory and not passes_on:
                return None
        else:
            return None
        if not passes_on:
            return function, literal
    return None


_FIELD_DEPTH = 6
# How many places of one document a type is followed from.
_FIELD_PLACES = 16


def _placed_arguments(entries):
    """(root type ids, arguments) of the types one written type names:
    ``entries`` are (type id, of), ``of`` being (id of the generic type
    whose type argument it is written as, position) or None. A type written
    as an argument of another type among them is placed by that type's
    field (``arguments``: {generic type id: {position: [type ids]}}); the
    others are the roots."""
    present = {i for i, _ in entries}
    roots, arguments = [], {}
    for found, of in entries:
        if of is not None and of[0] in present and of[0] != found:
            arguments.setdefault(of[0], {}).setdefault(of[1], []).append(found)
        else:
            roots.append(found)
    return list(dict.fromkeys(roots)), arguments


def _yielded(entries, held):
    """``entries`` ((type id, of), as ``_placed_arguments`` takes them) with
    each type argument that its generic holds in no field of its own taken
    as a root: a generic whose fields never hold that type parameter (only
    its methods return it, ``ApiResponse<T> { raw: Response; value():
    Promise<T> }``) is a handle on the value, not the document, so the
    document is the argument. ``held(generic id)`` gives the positions the
    generic's own fields hold, None when that is not known (then the
    argument stays with its generic)."""
    present = {i for i, _ in entries}
    found = []
    for type_id, of in entries:
        if of is not None and of[0] in present and of[0] != type_id:
            positions = held(of[0])
            if positions is not None and of[1] not in positions:
                of = None
        found.append((type_id, of))
    return found


def _script_type_parameters_held(compiler, definitions):
    """``held`` for ``_yielded``: the type parameter positions the fields of
    a TypeScript declaration hold, from the compiler's facts; None for any
    other declaration, or one that extends another (whose fields may hold
    what it passes on)."""
    fields = defaultdict(list)
    for (file, name, line), members in compiler.fields.items():
        fields[(file, name)].append((line, members))
    cache = {}

    def held(type_id):
        if type_id in cache:
            return cache[type_id]
        definition = definitions.get(type_id)
        found = None
        if definition is not None and definition.file.endswith(_SCRIPT_SUFFIXES):
            name = definition.symbol.rsplit(".", 1)[-1]
            found = set()
            for line, members in fields.get((definition.file, name), ()):
                if not definition.line <= line <= definition.end_line:
                    continue
                if any(member[0] is None for member in members):
                    found = None
                    break
                for positions in compiler.field_parameters.get(
                    (definition.file, name, line), {}
                ).values():
                    found.update(positions)
        cache[type_id] = found
        return found

    return held


def _carry_field_types(
    roots,
    edges,
    definitions,
    declaration,
    go_structs,
    ts_fields,
    python_index,
    symbol_node,
    repo_url,
    relationships,
    members_of=None,
    ts_field_parameters=None,
):
    """Add a CARRIES edge from each route or destination to the types the
    fields of the types it carries hold, transitively (breadth first, so
    the shortest chain of fields is the one recorded, up to _FIELD_DEPTH
    fields deep); a type it already carries is not added again, which also
    cuts cycles. Library types have no declaration in the repository and
    are not followed. ``members_of(definition, sending)`` gives the fields
    of a type that travel in a document and whether its reader folds case
    (``WIRE_NAMES``), or None: each edge, the roots' too, is marked with
    where in the document its type sits and the names its fields travel
    under (wire_fields). A field written with its holder's own type
    parameter (``items: T[]``) holds what the root's written type gives it
    (each root's ``arguments``: {generic type id: {position: [type ids]}},
    ``ApiResponse<Page<Item>>``), placed under that field; an interface
    field the code sets from a value of a known type holds that type
    (``arguments``: {("field", file, line): [type ids]}). Returns (edges
    added, field types not resolved, edges marked)."""
    go_by_name = defaultdict(list)
    for struct in go_structs:
        go_by_name[(struct.file, struct.name)].append(struct)
    ts_by_name = defaultdict(list)
    for (file, name, line), fields in (ts_fields or {}).items():
        ts_by_name[(file, name)].append((line, fields))
    python = []
    memo = {}

    def fields_of(definition):
        """[(field or None, file, line, declaration ids, unresolved,
        embedded, own type parameter positions, {declaration id: names of
        the inline object members it is written under})], and the
        language, of a type declaration."""
        if definition.id in memo:
            return memo[definition.id]
        name = definition.symbol.rsplit(".", 1)[-1]

        def within(line):
            return definition.line <= line <= definition.end_line

        found, language = [], None
        if definition.file.endswith(".go"):
            language = "go"
            for struct in go_by_name.get((definition.file, name), ()):
                if not within(struct.line):
                    continue
                for field in struct.fields:
                    ids = [declaration(f, n, line) for f, line, n in field.types]
                    found.append(
                        (
                            field.name,
                            definition.file,
                            field.line,
                            [i for i in ids if i is not None],
                            int(field.interface),
                            field.embedded,
                            (),
                            {},
                        )
                    )
        elif definition.file.endswith((".py", ".pyi")):
            language = "python"
            if not python:
                python.append(python_index())
            references, trees = python[0]
            if definition.file in trees:
                for (
                    field,
                    line,
                    classes,
                    unresolved,
                    parameters,
                ) in python_payloads.class_fields(references, trees, definition):
                    found.append(
                        (
                            field,
                            definition.file,
                            line,
                            [c.id for c in classes],
                            unresolved,
                            field is None,
                            parameters,
                            {},
                        )
                    )
                for languages, read in field_types():
                    if language not in languages:
                        continue
                    for field, line, classes, unresolved in read(
                        references, trees, definition
                    ):
                        found.append(
                            (
                                field,
                                definition.file,
                                line,
                                [c.id for c in classes],
                                unresolved,
                                False,
                                (),
                                {},
                            )
                        )
        else:
            language = "typescript"
            for line, fields in ts_by_name.get((definition.file, name), ()):
                if not within(line):
                    continue
                held = (ts_field_parameters or {}).get(
                    (definition.file, name, line), {}
                )
                for field, at, types, unresolved in fields:
                    ids, inner = [], {}
                    for t in types:
                        found_id = declaration(t[0], t[1], t[2])
                        if found_id is None:
                            continue
                        ids.append(found_id)
                        # Written inside an inline object type: under its
                        # members' names (``credits: {cast: Cast[]}``).
                        if getattr(t, "inner", ()):
                            inner.setdefault(found_id, t.inner)
                    found.append(
                        (
                            field,
                            definition.file,
                            at,
                            ids,
                            unresolved,
                            field is None,
                            held.get((field, at), ()),
                            inner,
                        )
                    )
        memo[definition.id] = (found, language)
        return memo[definition.id]

    marked = 0

    def mark(properties, definition, direction, side, path):
        """Mark a CARRIES edge with the fields its type sends under each
        name; returns those fields, or None."""
        nonlocal marked
        if members_of is None or definition is None:
            return None
        sending = (direction == "response") == (side is None)
        found = members_of(definition, sending, bases_of, side == "client")
        if found is None:
            return None
        members, fold_case = found
        properties.update(
            wire_fields.edge_properties(definition.file, members, path, fold_case)
        )
        marked += 1
        return members

    def bases_of(definition):
        """The repository's declarations a type extends, as its fields read
        them (members named None)."""
        return [
            definitions[i]
            for field, _, _, ids, _, _, _, _ in fields_of(definition)[0]
            if field is None
            for i in ids
            if i in definitions
        ]

    def wire_hop(members, field, file, line, embedded):
        """(name, flattened) the field followed travels under in its
        holder; None when it is not sent or not known."""
        if members is None:
            return None
        for member, at, name, *where in members:
            if at != line or (where and where[0] is not None and where[0] != file):
                continue
            if member == field or (member is None and embedded):
                return name, name is None
        # A base class or interface: its fields are the holder's own.
        return (None, True) if field is None else None

    added, unresolved_total = 0, 0
    counted = set()
    places = defaultdict(int)
    for (
        labels,
        name,
        direction,
        root_id,
        key,
        side,
        properties,
        path,
        arguments,
    ) in roots:
        root_path = tuple(path)
        root_members = mark(
            properties, definitions.get(root_id), direction, side, root_path
        )
        queue = [(root_id, (), root_path, root_members, (root_id,))]
        while queue:
            current, via, wire_via, holder, chain = queue.pop(0)
            definition = definitions.get(current)
            if definition is None or len(via) >= _FIELD_DEPTH:
                continue
            fields, language = fields_of(definition)
            owner = definition.symbol.rsplit(".", 1)[-1]
            given = (arguments or {}).get(current, {})
            for field, file, line, ids, unresolved, embedded, held, inner in fields:
                if unresolved and (current, field, line) not in counted:
                    counted.add((current, field, line))
                    unresolved_total += unresolved
                # What the root's written type gives the holder's own type
                # parameters the field is written with.
                placed = [t for position in held for t in given.get(position, ())]
                # What the code put in the field itself, where it is known
                # (an interface field set from a value of a known type).
                placed += (arguments or {}).get(("field", file, line), ())
                for target_id in dict.fromkeys([*ids, *placed]):
                    target = definitions.get(target_id)
                    if target is None:
                        continue
                    hop = (
                        f"{owner}.{field}"
                        if field is not None
                        else f"{owner}({target.symbol.rsplit('.', 1)[-1]})"
                    )
                    travels = (
                        None
                        if wire_via is None
                        else wire_hop(holder, field, file, line, embedded)
                    )
                    wire_path = (
                        None
                        if travels is None
                        else wire_via
                        if travels[1]
                        else (*wire_via, travels[0], *inner.get(target_id, ()))
                    )
                    # A type the document holds at several places (a list's
                    # page and a single item, two fields of one type) is
                    # followed from each, up to _FIELD_PLACES places.
                    edge = (
                        name,
                        target_id,
                        direction,
                        key,
                        side,
                        *(root_path if wire_path is None else wire_path),
                    )
                    # A type holding itself (directly or through others) is
                    # not followed into itself again.
                    if (
                        edge in edges
                        or target_id in chain
                        or places[edge[:5]] >= _FIELD_PLACES
                    ):
                        continue
                    edges.add(edge)
                    places[edge[:5]] += 1
                    path = (*via, hop)
                    properties = {
                        "direction": direction,
                        **({"body_key": key} if key else {}),
                        "via_field": hop,
                        "via": list(path),
                        **({"side": side} if side else {}),
                        "file_path": file,
                        "line": line,
                        **_evidence(FIELD_TYPE_RULES[language]),
                    }
                    members = (
                        None
                        if wire_path is None
                        else mark(properties, target, direction, side, wire_path)
                    )
                    queue.append(
                        (target_id, path, wire_path, members, (*chain, target_id))
                    )
                    target_labels, target_name = symbol_node(target_id)
                    added += 1
                    relationships.append(
                        RelationshipData(
                            "CARRIES",
                            labels,
                            {"qualified_name": name, "repo_url": repo_url},
                            target_labels,
                            {"qualified_name": target_name, "repo_url": repo_url},
                            properties,
                        )
                    )
    return added, unresolved_total, marked


_SCRIPT_SUFFIXES = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")
_FUNCTION_NODES = {
    "script": (
        "function_declaration",
        "generator_function_declaration",
        "function_expression",
        "function",
        "generator_function",
        "arrow_function",
        "method_definition",
    ),
    "python": ("function_definition",),
    "go": ("function_declaration", "method_declaration", "func_literal"),
}


def _innermost(tree, line, column, kinds):
    """The innermost node of one of ``kinds`` holding (line, column)."""
    point = (line - 1, column)
    node = tree.root_node.descendant_for_point_range(point, point)
    while node is not None and node.type not in kinds:
        node = node.parent
    return node


def _byte_offset(content, line, column):
    """The byte offset of a 1-based line and 0-based byte column."""
    at = 0
    for _ in range(line - 1):
        found = content.find(b"\n", at)
        if found < 0:
            return None
        at = found + 1
    return at + column


# A SCIP symbol of a type (``.../Name#``) and of a member of one
# (``.../Name#member.``).
_INDEX_TYPE = re.compile(r"(?:^|[/#.])(`[^`]+`|[^/#.`\s]+)#$")
_INDEX_MEMBER = re.compile(r"^(.*#)(`[^`]+`|[^#./()`:\s]+)\.$")


def _typed_call_start(tree, request, at):
    """The byte where the compiler starts the request's call: the call at
    ``at``, or the call the request's URL, found at ``at``, is passed to as
    an argument of its own (``fetchJson<T>("/items", init)``, as a client
    generated from an API document sends). The grammar reads ``await
    client.get<T>(...)`` as a call of ``await client.get`` with type
    arguments, so the call it records starts at ``await``; the compiler's
    call starts after it."""
    call = _innermost(tree, request.line, request.column, ("call_expression",))
    callee = None if call is None else call.child_by_field_name("function")
    if call is None or callee is None:
        return at
    if call.start_byte != at:
        arguments = call.child_by_field_name("arguments")
        if arguments is None or not any(
            a.start_byte == at for a in arguments.named_children
        ):
            return at
    if callee.type == "await_expression":
        inner = [c for c in callee.named_children if c.type != "comment"]
        if len(inner) == 1:
            return inner[0].start_byte
    return call.start_byte


def _function_around(source, line):
    """(start byte, end byte) of the innermost function holding the end
    of ``line`` of ``source`` ((language, content, tree)), or None."""
    if source is None:
        return None
    _, content, tree = source
    span = _line_span(content, line)
    if span is None:
        return None
    column = max(len(content[span[0] : span[1]].rstrip()) - 1, 0)
    function = _innermost(
        tree,
        line,
        column,
        tuple(k for kinds in _FUNCTION_NODES.values() for k in kinds),
    )
    return None if function is None else (function.start_byte, function.end_byte)


def _line_span(content, line):
    """(first byte, end byte) of a 1-based line, or None."""
    first = _byte_offset(content, line, 0)
    if first is None:
        return None
    end = content.find(b"\n", first)
    return first, len(content) if end < 0 else end


def _class_argument(compiler, file, cls, holder, index, depth=0):
    """What the class ``cls`` (span) of ``file`` gives the type parameter
    ``index`` of the generic class ``holder`` (file, span) it extends,
    directly or through other generic bases: ("types", declarations), or
    ("parameter", index) of its own type parameters; None when it does not
    extend it."""
    base = compiler.class_bases.get(file, {}).get(cls)
    if base is None or depth > _TYPE_PARAMETER_DEPTH:
        return None
    (base_file, start, end), given = base
    if (base_file, (start, end)) == holder:
        return given[index] if index < len(given) else None
    found = _class_argument(compiler, base_file, (start, end), holder, index, depth + 1)
    if found is not None and found[0] == "parameter":
        return given[found[1]] if found[1] < len(given) else None
    return found


_CLASS_NODES = ("class_declaration", "abstract_class_declaration", "class")


def _classes_declared_on(classes, tree, first, end):
    """The class spans (as the compiler gives them) declared on the line
    spanning ``first`` to ``end``: starting on it, or named on it after
    decorators written on lines before (``@Injectable()`` above ``export
    class X``), whose span the compiler starts at the decorators."""
    found = [cls for cls in classes if first <= cls[0] < end]
    if found or tree is None:
        return found
    node = tree.root_node.descendant_for_byte_range(first, end - 1)
    while node is not None:
        for declared in (node, node.child_by_field_name("declaration")):
            if declared is None:
                continue
            name = declared.child_by_field_name("name")
            if (
                declared.type in _CLASS_NODES
                and name is not None
                and first <= name.start_byte < end
            ):
                return [
                    cls
                    for cls in classes
                    if cls[0] <= name.start_byte and cls[1] == declared.end_byte
                ]
        node = node.parent
    return []


def _substituted(compiler, trees, holder, index, chain, depth=0):
    """The declarations the type parameter ``index`` of ``holder`` (file,
    span of a function or class) stands for, followed out through
    ``chain``, the calls ("file:line") from the site outward: a call
    typed at that position gives its type argument, or passes on a type
    parameter of its own function or class, also wrapped in a type of its
    own (``get<Page<T>>``: Page and what T stands for); a subclass
    declaration gives what it extends the class with. None when the chain
    gives no type."""
    for position, call in enumerate(chain):
        file, _, line = call.rpartition(":")
        _, content = trees.get(file, (None, None))
        span = (
            None
            if content is None or not line.isdigit()
            else _line_span(content, int(line))
        )
        if span is None:
            return None
        first, end = span
        classes = _classes_declared_on(
            compiler.class_bases.get(file, {}), trees[file][0], first, end
        )
        if len(classes) == 1:
            found = _class_argument(compiler, file, classes[0], holder, index)
            if found is None:
                return None
            if found[0] == "types":
                return found[1] or None
            holder, index = (file, classes[0]), found[1]
            continue
        typed = compiler.typed_args.get(file, {})
        parameters = compiler.type_parameter_args.get(file, {})
        calls = {span for span in (*typed, *parameters) if first <= span[0] < end}
        if len(calls) != 1:
            return None
        (call_span,) = calls
        given = typed.get(call_span, ())
        written = given[index] if index < len(given) else ()
        passed = parameters.get(call_span, ())
        held = passed[index] if index < len(passed) else None
        if held is None:
            return written or None
        wrapped, inner = held
        if not wrapped:
            holder, index = (file, inner[0][0]), inner[0][1]
            continue
        return _held_types(
            compiler, trees, file, written, inner, chain[position + 1 :], depth + 1
        )
    return None


def _held_types(compiler, trees, file, written, held, chain, depth=0):
    """The declarations a type argument written with type parameters
    (``Page<T>``) names: those it is written with, and what each type
    parameter (``held``: (span of its function or class, index)) stands
    for through ``chain``; None when there are none."""
    found = list(written)
    if depth <= _TYPE_PARAMETER_DEPTH:
        for span, index, of in held:
            found += (
                t if of is None or getattr(t, "of", None) else ts_facts.TypeRef(t, of)
                for t in _substituted(
                    compiler, trees, (file, span), index, chain, depth
                )
                or ()
            )
    return tuple(found) or None


def _argument_reply(compiler, file, at):
    """The declarations of the type argument that the innermost typed call
    holding byte ``at`` in its arguments returns (``typed_replies``), or
    None."""
    holding = [
        span for span in compiler.typed_replies.get(file, {}) if span[0] < at < span[1]
    ]
    if not holding:
        return None
    span = min(holding, key=lambda s: s[1] - s[0])
    index = compiler.typed_replies[file][span]
    given = compiler.typed_args.get(file, {}).get(span, ())
    return given[index] if index < len(given) else None


def _caller_replies(request, tree, at, trees, scripts, shaped=None):
    """[(types, rule)]: what each caller of the shared helper that makes
    ``request`` takes the reply as (``argument_from``). When the helper's
    request call is typed with a type parameter of the function or class
    around it (``axios.get<T>(url)`` inside ``get<T>(url)``), the type
    the calls between each caller and the site give it, a subclass's
    declaration included; else what the caller reads off a reply typed
    any (``shaped``: {site: Shape}, rule "read-shape", the Shape in place
    of the types); else the caller function's written return type."""
    compiler = scripts.compiler
    start = _typed_call_start(tree, request, at)
    held = next(
        (
            given[0]
            for span, given in compiler.type_parameter_args.get(
                request.file, {}
            ).items()
            if span[0] == start
        ),
        None,
    )
    parameter, wrapped = None, None
    if held is not None and not held[0]:
        parameter = held[1][0]
    elif held is not None:
        # Written with type parameters (``get<Page<T>>``): the type it is
        # written with, and what each parameter stands for.
        written = next(
            (
                given[0]
                for span, given in compiler.typed_args.get(request.file, {}).items()
                if span[0] == start and given
            ),
            (),
        )
        wrapped = (written, held[1])
    helper = _innermost(tree, request.line, request.column, _FUNCTION_NODES["script"])
    if parameter is None and wrapped is None and helper is not None:
        # The helper returns its own type parameter (``Promise<T>``). A
        # request typed with the parameter inside another type
        # (``get<APIResponse<T>>``) is read as written: that is the reply
        # on the wire, whatever part of it the helper hands on.
        index = next(
            (
                given
                for span, given in compiler.return_parameters.get(
                    request.file, {}
                ).items()
                if span[1] == helper.end_byte
            ),
            None,
        )
        if index is not None:
            parameter = ((helper.start_byte, helper.end_byte), index)
    replies = []
    for site in request.argument_from:
        file, _, line = site.rpartition(":")
        if not line.isdigit() or not file.endswith(_SCRIPT_SUFFIXES):
            continue
        chain = (*reversed(getattr(site, "through", ())), site)
        if parameter is not None:
            types = _substituted(
                compiler, trees, (request.file, parameter[0]), parameter[1], chain
            )
            if types:
                replies.append((types, "script-type-argument"))
                continue
        if wrapped is not None:
            types = _held_types(compiler, trees, request.file, *wrapped, chain)
            if types and len(types) > len(wrapped[0]):
                replies.append((types, "script-type-argument"))
                continue
        if shaped and site in shaped:
            replies.append((shaped[site], "read-shape"))
            continue
        line = int(line)
        caller_tree, content = trees.get(file, (None, None))
        span = None if caller_tree is None else _line_span(content, line)
        if span is None:
            continue
        # Read at the line's end, inside the call.
        column = max(len(content[span[0] : span[1]].rstrip()) - 1, 0)
        function = _innermost(caller_tree, line, column, _FUNCTION_NODES["script"])
        if function is None:
            continue
        replies += [
            (types, "script-return")
            for span, types in compiler.returns.get(file, {}).items()
            if span[1] == function.end_byte
        ]
    return replies


def _describing_request(function, tree, request, content):
    """The name node of ``function`` when it returns an object literal
    holding the request's URL (``return {path: urlPath, method}``, the URL
    written there or in a variable bound to it): it describes the request
    for another function to send. None otherwise."""
    if function is None:
        return None
    url = _innermost(
        tree,
        request.line,
        request.column,
        ("template_string", "string", "binary_expression"),
    )
    if url is None:
        return None
    holder = url
    while holder is not None and holder.type not in (
        "variable_declarator",
        *_FUNCTION_NODES["script"],
    ):
        holder = holder.parent
    bound = None
    if holder is not None and holder.type == "variable_declarator":
        name = holder.child_by_field_name("name")
        if name is not None and name.type == "identifier":
            bound = content[name.start_byte : name.end_byte]
    body = function.child_by_field_name("body")
    stack = [] if body is None else list(body.named_children)
    while stack:
        node = stack.pop()
        if node.type in _FUNCTION_NODES["script"]:
            continue
        if node.type != "return_statement":
            stack.extend(node.named_children)
            continue
        value = node.named_children[0] if node.named_children else None
        while value is not None and value.type in (
            "parenthesized_expression",
            "as_expression",
            "satisfies_expression",
        ):
            value = value.named_children[0] if value.named_children else None
        if value is None or value.type != "object":
            continue
        for entry in value.named_children:
            held = (
                entry.child_by_field_name("value")
                if entry.type == "pair"
                else entry
                if entry.type == "shorthand_property_identifier"
                else None
            )
            if held is None:
                continue
            if held.start_byte <= url.start_byte and url.end_byte <= held.end_byte:
                return _function_name_node(function)
            if bound is not None and content[held.start_byte : held.end_byte] == bound:
                return _function_name_node(function)
    return None


def _returns_call(function, at):
    """Whether ``function`` returns a call holding byte ``at``, the
    request (``return f(...)``, ``return await f({url})``, or an arrow
    function's expression body)."""
    if function is None:
        return False
    node = function.descendant_for_byte_range(at, at)
    while node is not None and node != function:
        if node.type == "call_expression":
            holder = node.parent
            while holder is not None and holder.type in (
                "await_expression",
                "parenthesized_expression",
            ):
                holder = holder.parent
            if holder is not None and (
                holder.type == "return_statement"
                or (holder == function and function.type == "arrow_function")
            ):
                return True
        node = node.parent
    return False


def _function_name_node(function):
    if function.type != "arrow_function" and function.type != "function_expression":
        return function.child_by_field_name("name")
    holder = function.parent
    if holder is not None and holder.type == "variable_declarator":
        return holder.child_by_field_name("name")
    return None


def _callers(index, trees, file, name):
    """(file, function node) of each function calling the one whose name
    node, in ``file``, is ``name``, as the index resolves the references."""
    site = (file, name.start_point.row + 1, name.start_point.column)
    found = []
    for caller_file, line, column, _ in index.references_to([site]):
        tree, _ = trees.get(caller_file, (None, None))
        if tree is None:
            continue
        function = _innermost(tree, line, column, _FUNCTION_NODES["script"])
        if function is not None and (caller_file, function) not in found:
            found.append((caller_file, function))
    return found


def _client_reply_types(linked, trees, scripts, go_calls, python_index, declaration):
    """What each linked request's code takes the reply as: {"links":
    [(route name, request, declaration id, rule, of)], "shapes": [(route
    name, request, Shape)] of replies typed any that the code reads
    members off, "unresolved": count}; ``of`` is (declaration id, position) of the generic type whose
    type argument the type is written as, else None.
    ``linked`` holds (request, route name) pairs; ``python_index`` makes
    the scip-python references on first use; ``declaration(file, name,
    line)`` gives a type's declaration id. A request whose function names
    no repository type gives nothing."""
    links, shapes, unresolved, index = [], [], 0, None

    def read_shape(file, start=None, line=None):
        """The Shape of the reads off the call typed any starting at byte
        ``start`` of ``file``, or else the one call so typed starting on
        ``line``."""
        found = scripts.compiler.read_shapes.get(file, {}) if scripts else {}
        if start is not None:
            return next((v for span, v in found.items() if span[0] == start), None)
        _, content = trees.get(file, (None, None))
        if content is None:
            return None
        encoded = content if isinstance(content, bytes) else content.encode("utf-8")
        on_line = [
            v
            for span, v in found.items()
            if encoded.count(b"\n", 0, span[0]) + 1 == line
        ]
        return on_line[0] if len(on_line) == 1 else None

    def owner(written):
        of = getattr(written, "of", None)
        found = None if of is None else declaration(of[0], of[1], of[2])
        return None if found is None else (found, of[3])

    for request, route_name in linked:
        tree, content = trees.get(request.file, (None, None))
        if tree is None:
            continue
        if request.file.endswith(_SCRIPT_SUFFIXES):
            if scripts is None:
                continue
            at = _byte_offset(content, request.line, request.column)
            if at is None:
                continue
            if request.argument_from:
                # A shared helper's callers give the URL, so they give the
                # reply too; the helper's own types are its envelope.
                shaped = {}
                for site in request.argument_from:
                    file, _, line = site.rpartition(":")
                    if line.isdigit() and file.endswith(_SCRIPT_SUFFIXES):
                        found = read_shape(file, line=int(line))
                        if found is not None:
                            shaped[site] = found
                for types, rule in _caller_replies(
                    request, tree, at, trees, scripts, shaped
                ):
                    if rule == "read-shape":
                        shapes.append((route_name, request, types))
                        continue
                    for written in types:
                        found = declaration(*written[:3])
                        if found is not None:
                            links.append(
                                (
                                    route_name,
                                    request,
                                    found,
                                    CLIENT_REPLY_RULES[rule],
                                    owner(written),
                                )
                            )
                continue
            given = _argument_reply(scripts.compiler, request.file, at)
            if given:
                # Made inside the arguments of a call whose function
                # returns the type argument (a generated fetcher).
                for written in given:
                    found = declaration(*written[:3])
                    if found is not None:
                        links.append(
                            (
                                route_name,
                                request,
                                found,
                                CLIENT_REPLY_RULES["script-type-argument"],
                                owner(written),
                            )
                        )
                continue
            start = _typed_call_start(tree, request, at)
            if not any(
                span[0] == start
                for span in scripts.compiler.typed_calls.get(request.file, {})
            ):
                found = read_shape(request.file, start=start)
                if found is not None:
                    # A reply typed any, read member by member.
                    shapes.append((route_name, request, found))
                    continue
                function = _innermost(
                    tree, request.line, request.column, _FUNCTION_NODES["script"]
                )
                name = (
                    _function_name_node(function)
                    if _returns_call(function, at)
                    else None
                )
                if name is not None:
                    # The function returns the call: its callers take the
                    # reply, and read it where it is typed any.
                    read = scripts.compiler.read_callees.get(
                        (
                            request.file,
                            name.start_point.row + 1,
                            name.start_point.column,
                        ),
                        [],
                    )
                    shapes.extend((route_name, request, found) for found in read)
                    if read:
                        continue
            for facts, rule in (
                (scripts.compiler.typed_calls, "script-type-argument"),
                (scripts.compiler.returns, "script-return"),
            ):
                if rule == "script-type-argument":
                    # The request call itself, not a call holding it.
                    start = _typed_call_start(tree, request, at)
                    holding = [
                        span for span in facts.get(request.file, {}) if span[0] == start
                    ]
                else:
                    # The innermost function holding the request, not one
                    # around it (spans end where the syntax tree's do; a
                    # decorated method's start differs).
                    function = _innermost(
                        tree, request.line, request.column, _FUNCTION_NODES["script"]
                    )
                    holders = [(request.file, function)]
                    name = _describing_request(function, tree, request, content)
                    if name is not None:
                        # It builds the request's description: its callers
                        # send it and take the reply.
                        if index is None:
                            index = python_index()
                        holders = _callers(index, trees, request.file, name)
                    holding = [
                        (file, span)
                        for file, function in holders
                        for span in facts.get(file, {})
                        if function is not None and span[1] == function.end_byte
                    ]
                if not holding:
                    continue
                if rule == "script-type-argument":
                    holding = [(request.file, min(holding, key=lambda s: s[1] - s[0]))]
                types = [
                    written for file, span in holding for written in facts[file][span]
                ]
                for written in types:
                    found = declaration(*written[:3])
                    if found is not None:
                        links.append(
                            (
                                route_name,
                                request,
                                found,
                                CLIENT_REPLY_RULES[rule],
                                owner(written),
                            )
                        )
                break
        elif request.file.endswith(".py"):
            function = _innermost(
                tree, request.line, request.column, _FUNCTION_NODES["python"]
            )
            if function is None:
                continue
            if index is None:
                index = python_index()
            classes, missing = python_payloads.function_replies(
                index,
                {request.file: (content, tree)},
                request.file,
                function,
            )
            unresolved += missing
            links.extend(
                (route_name, request, c.id, CLIENT_REPLY_RULES["python-return"], None)
                for c in classes
            )
        elif request.file.endswith(".go"):
            function = _innermost(
                tree, request.line, request.column, _FUNCTION_NODES["go"]
            )
            if function is None:
                continue
            start = (function.start_point.row + 1, function.start_point.column)
            end = (function.end_point.row + 1, function.end_point.column)
            calls = [
                c
                for c in go_calls.get(request.file) or ()
                if start <= (c.line, c.column) < end
            ]
            for sent, where in client_replies(function, content, calls):
                if where is None:
                    continue  # a library's type
                found = declaration(where[0], sent[1], where[1])
                if found is None:
                    unresolved += 1
                    continue
                links.append(
                    (route_name, request, found, CLIENT_REPLY_RULES["go-decode"], None)
                )
    return {"links": links, "shapes": shapes, "unresolved": unresolved}


def _passed_body(compiler, trees, site):
    """The declarations of the body a shared helper's caller ``site`` sends
    through the calls it reaches the helper by (``CallSite.through``): from
    the innermost, the parameters of the function around each call, as
    written, else as the type parameter of its function or class that the
    calls further out (a subclass declaration among them) give. None when
    none of them names a type."""
    chain = (*reversed(site.through), site)
    for at, call in enumerate(chain):
        file, _, line = call.rpartition(":")
        tree, content = trees.get(file, (None, None))
        span = (
            None
            if tree is None or not line.isdigit()
            else _line_span(content, int(line))
        )
        if span is None:
            return None
        column = max(len(content[span[0] : span[1]].rstrip()) - 1, 0)
        function = _innermost(tree, int(line), column, _FUNCTION_NODES["script"])
        if function is None:
            continue
        written = [
            types
            for (_, last), types in compiler.takes.get(file, {}).items()
            if last == function.end_byte
        ]
        if written:
            return tuple(t for types in written for t in types)
        for (_, last), held in compiler.takes_parameters.get(file, {}).items():
            if last != function.end_byte:
                continue
            for holder, index in held:
                given = _substituted(
                    compiler, trees, (file, holder), index, chain[at + 1 :]
                )
                if given:
                    return given
    return None


def _client_body_types(linked, trees, scripts, declaration, mapped=None):
    """{"links": [(route name, request, type id, rule)]}: the types a
    JavaScript or TypeScript client sends as the body of each linked
    request with a body (POST, PUT, PATCH): the values the innermost
    function holding it serializes, else the types the functions it calls
    to map a value into a document take (``mapped(file, start, end)``:
    type ids), else the types its parameters are written with. A request made by a shared helper whose callers give it
    the URL (``argument_from``) is read in each caller's function, never
    in the helper, whose parameters are the request's options."""
    links = []
    if scripts is None:
        return {"links": links}
    for request, route_name in linked:
        if (request.method or "").upper() not in _BODY_METHODS:
            continue
        sites = (
            [(request.file, request.line, request.column, None)]
            if not request.argument_from
            else [
                (a.rpartition(":")[0], int(a.rpartition(":")[2]), None, a)
                for a in request.argument_from
                if a.rpartition(":")[2].isdigit()
            ]
        )
        for file, line, column, site in sites:
            if site is not None and getattr(site, "through", ()):
                given = _passed_body(scripts.compiler, trees, site)
                if given:
                    links += [
                        (route_name, request, i, CLIENT_BODY_RULES["script-parameter"])
                        for i in dict.fromkeys(
                            declaration(type_file, type_name, type_line)
                            for type_file, type_name, type_line, _ in given
                        )
                        if i is not None
                    ]
                    continue
            if not file.endswith(_SCRIPT_SUFFIXES):
                continue
            tree, content = trees.get(file, (None, None))
            if tree is None:
                continue
            if column is None:
                # A caller's line: read at its end, inside the call.
                text = (
                    content.split(b"\n")[line - 1]
                    if line <= content.count(b"\n") + 1
                    else b""
                )
                column = max(len(text.rstrip()) - 1, 0)
            function = _innermost(tree, line, column, _FUNCTION_NODES["script"])
            if function is None:
                continue
            start, end = function.start_byte, function.end_byte
            found, rule = [], "script-sent"
            for (first, last), types in scripts.compiler.types.get(file, {}).items():
                if start <= first and last <= end:
                    found += [
                        declaration(type_file, type_name, type_line)
                        for type_file, type_name, type_line, _ in types
                    ]
            if not any(found) and mapped is not None:
                rule = "script-mapped"
                found = mapped(file, start, end)
            if not any(found):
                rule = "script-parameter"
                found = [
                    declaration(type_file, type_name, type_line)
                    for (first, last), types in scripts.compiler.takes.get(
                        file, {}
                    ).items()
                    if last == end
                    for type_file, type_name, type_line, _ in types
                ]
            links += [
                (route_name, request, i, CLIENT_BODY_RULES[rule])
                for i in dict.fromkeys(found)
                if i is not None
            ]
    return {"links": links}


def _declaration_node(tree, definition):
    """The tree-sitter node of a declaration: the function, method or func
    literal spanning exactly its lines and columns."""
    start = (definition.line - 1, definition.column)
    end = (definition.end_line - 1, definition.end_column)
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        if node.start_point > start or node.end_point < end:
            continue
        if (
            tuple(node.start_point) == start
            and tuple(node.end_point) == end
            and node.type
            in ("function_declaration", "method_declaration", "func_literal")
        ):
            return node
        stack.extend(node.children)
    return None


# Modules whose go.mod requires one of these may call generated clients.
_GO_RPC_MODULES = (
    "google.golang.org/grpc",
    "connectrpc.com/connect",
    "github.com/bufbuild/connect-go",
)


# An rpc's wire name as a Go string literal: "/package.Service/Method".
_WIRE_NAME = re.compile(rb'"/[A-Za-z_][\w.]*/[A-Za-z_]\w*"')


def _go_servers(root, sources):
    """(GoServers, GoCalls, GoWireCalls, proto dependencies): the gRPC and
    Connect registrations the Go type checker reads in the Go files that
    may hold one, and the method calls (and wire stub calls) of every Go
    file of a module that requires gRPC or Connect, or of every module when
    the repository generates clients (a generated client reaches files
    through fields and parameters), and the descriptors of the generated
    code those files import from other modules (go_facts
    proto_dependencies)."""
    files = [
        c.file
        for c, content, _ in sources
        if c.language == "go"
        and c.file.endswith(".go")
        and (
            (b"Register" in content and b"Server(" in content)
            or (b"connect." in content and b"Handler(" in content)
        )
    ]
    modules = []
    for directory in _go_modules(root, sources):
        try:
            text = (root / directory / "go.mod").read_text(
                encoding="utf-8", errors="replace"
            )
        except OSError:
            continue
        if any(path in text for path in _GO_RPC_MODULES):
            modules.append(directory)
    go_files = [
        c.file for c, _, _ in sources if c.language == "go" and c.file.endswith(".go")
    ]
    if any(f.endswith(("_grpc.pb.go", ".connect.go")) for f in go_files) or any(
        c.language == "go"
        and b"DO NOT EDIT" in content
        and _WIRE_NAME.search(content) is not None
        for c, content, _ in sources
    ):
        # The repository generates clients (a generated file that sends an
        # rpc by its wire name, whatever generator wrote it): any module
        # may use them.
        modules = [""]
    clients = [
        f for f in go_files if any(not d or f.startswith(d + "/") for d in modules)
    ]
    if not files and not clients:
        return (), (), (), ()
    facts = go_facts.collect(
        root,
        sorted({*files, *clients}),
        list(_go_modules(root, sources)),
    )
    client_files = set(clients)
    return (
        tuple(facts.servers),
        tuple(
            c for c in facts.calls if c.file in client_files and c.receiver is not None
        ),
        tuple(c for c in facts.wire_calls if c.file in client_files),
        tuple(facts.proto_dependencies),
    )


def _go_grpc_carriers(root, sources, grpc, definitions):
    """({(service, method): message types}, [(definition id, (service,
    method), carried types)]) from the Go type checker: the protobuf
    messages each gRPC method's linked Go stub calls pass or receive, and
    the Go functions whose signatures are built from them. A method gets
    message types only when every linked client call of it is Go, in a
    fully type-checked file, and matched to the checker's call, and every
    handler of it is in such a file too. Without the
    Go toolchain go_facts raises GoMissing."""
    calls = {c.id: c for c in grpc.calls}
    linked = defaultdict(list)
    for resolution in grpc.resolutions:
        if resolution.status == "linked":
            linked[(resolution.service, resolution.method)].append(
                calls[resolution.call_id]
            )
    if not any(c.file.endswith(".go") for found in linked.values() for c in found):
        return {}, []
    files = [
        c.file for c, _, _ in sources if c.language == "go" and c.file.endswith(".go")
    ]
    facts = go_facts.collect(root, files, list(_go_modules(root, sources)))
    unchecked = set(facts.uncovered) | set(facts.partial)
    written = {}
    for call in facts.calls:
        if call.name_line is not None and call.messages:
            written[(call.file, call.name_line, call.name_column, call.method)] = (
                call.messages
            )
    messages = {}
    for key, found in linked.items():
        types = set()
        for call in found:
            carried = (
                None
                if not call.file.endswith(".go") or call.file in unchecked
                else written.get((call.file, call.line, call.column, call.method))
            )
            if not carried:
                break
            types.update(carried)
        else:
            messages[key] = frozenset(types)
    # A handler outside the checked Go files may carry the messages unseen.
    files_of = {d.id: d.file for d in definitions}
    for handler in grpc.handlers:
        file = files_of.get(handler.handler_id, "")
        if not file.endswith(".go") or file in unchecked:
            messages.pop((handler.service, handler.method), None)
    if not messages:
        return {}, []
    carriers_of = defaultdict(set)
    for key, types in messages.items():
        for t in types:
            carriers_of[t].add(key)
    at = defaultdict(list)
    for d in definitions:
        if d.file.endswith(".go") and d.kind in ("Function", "Method"):
            at[(d.file, d.line)].append(d.id)
    carriers = []
    for signature in facts.signatures:
        found = at.get((signature.file, signature.line), ())
        if signature.file in unchecked or len(found) != 1:
            continue
        for key in sorted({k for t in signature.types for k in carriers_of[t]}):
            carried = sorted(t for t in signature.types if t in messages[key])
            carriers.append((found[0], key, carried))
    return messages, carriers


_GO_HELPER_DEPTH = 4


def _go_parameter_refs(function, file):
    """The gofacts references ("o", file, line, column) of a Go function's,
    method's or func literal's parameters."""
    found = set()
    parameters = function.child_by_field_name("parameters")
    for item in [] if parameters is None else parameters.named_children:
        if item.type == "parameter_declaration":
            for name in item.children_by_field_name("name"):
                found.add(
                    ("o", file, name.start_point.row + 1, name.start_point.column)
                )
    return found


def _go_func_literal(tree, line, column):
    """The func literal whose first parameter's name is written at ``line``
    (1-based) and ``column`` (0-based, bytes), else None."""
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        if node.type == "func_literal":
            parameters = node.child_by_field_name("parameters")
            first = None if parameters is None else parameters.named_children
            if first and first[0].type == "parameter_declaration":
                names = first[0].children_by_field_name("name")
                if names and (
                    names[0].start_point.row + 1,
                    names[0].start_point.column,
                ) == (line, column):
                    return node
        stack.extend(node.children)
    return None


def _php_wrapper_calls(sources):
    """{file: {method start byte: [("file:line", positional, named)]}}: the
    calls of PHP methods, through ``$this->m(...)`` in the class or a trait
    it uses, or through ``$this->property->m(...)`` on a typed property."""
    classes, calls = {}, []
    for coverage, content, tree in sources:
        if coverage.language != "php" or b"->" not in content:
            continue
        found_classes, found_calls = php_wrapper_facts(tree, content, coverage.file)
        for name, traits, methods, properties in found_classes:
            # A name declared twice is ambiguous: neither is followed.
            classes.setdefault(name, []).append(
                (coverage.file, traits, methods, properties)
            )
        calls.extend(found_calls)

    def declared(name, method, depth=0):
        """(file, start byte) of ``method`` in class ``name`` or its traits."""
        entries = classes.get(name, [])
        if len(entries) != 1 or depth > 4:
            return None
        file, traits, methods, _ = entries[0]
        if method in methods:
            return file, methods[method]
        found = {declared(t, method, depth + 1) for t in traits} - {None}
        return found.pop() if len(found) == 1 else None

    wrapped = {}
    for cls, prop, method, reference, positional, named in calls:
        owner = cls
        if prop is not None:
            entries = classes.get(cls, [])
            if len(entries) != 1 or prop not in entries[0][3]:
                continue
            owner = entries[0][3][prop]
        target = declared(owner, method)
        if target is not None:
            wrapped.setdefault(target[0], {}).setdefault(target[1], []).append(
                (reference, positional, named)
            )
    return wrapped


def _laravel_route_prefixes(root, sources, composer):
    """{route file: sorted (prefix, controller namespace)} that the PHP
    code of Laravel and Lumen projects loads route files with."""
    found = {}
    for coverage, content, tree in sources:
        if coverage.language != "php" or not any(
            needle in content
            for needle in (b"group", b"withRouting", b"loadRoutesFrom")
        ):
            continue
        framework, project = _composer_framework(root, coverage.file, composer)
        if framework is None:
            continue
        for target, prefix, namespace in route_loaders(
            tree, content, coverage.file, project
        ):
            found.setdefault(target, set()).add((prefix, namespace))
    return {target: sorted(settings) for target, settings in found.items()}


def _express_mounts(sources, references=None, scripts=None):
    """({file: {router name: full prefixes}} of Express routers, and
    koa-router routers the index resolves (``references``), mounted with
    ``use`` in other routers or apps, at paths that may be constants
    imported from other modules (``scripts``); {file: {router name: what
    the apps and routers it is mounted on run before its routes}})."""
    found = {
        coverage.file: express_routers(
            tree,
            content,
            None
            if references is None
            else _script_router_constructor(references, coverage.file),
            None
            if references is None
            else _script_mount_method(references, coverage.file),
            None if scripts is None else scripts.externals(coverage.file),
        )
        for coverage, content, tree in sources
        if coverage.language in ("javascript", "typescript")
        and (
            b"express" in content
            or b".use(" in content
            or b"Router" in content
            or b"Hono" in content
        )
    }
    if not any(facts[2] for facts in found.values()):
        return {}, {}
    # Every script module: a mounted router may be imported through one
    # that only re-exports it.
    files = {
        coverage.file
        for coverage, _, _ in sources
        if coverage.language in ("javascript", "typescript")
    }
    compiled = scripts.compiler.modules if scripts is not None else {}
    mounts, middleware = {}, {}
    for (file, name), prefixes in compose_express_prefixes(
        found,
        # The compiler's resolution (paths, package exports), else a
        # relative path.
        lambda f, m: compiled.get((f, m)) or resolve_script_module(f, m, files),
        None if references is None else references.definition_sites,
        {
            coverage.file: script_reexports(tree, content)
            for coverage, content, tree in sources
            if coverage.language in ("javascript", "typescript")
            and b"export" in content
            and b"from" in content
        },
        middleware,
    ).items():
        mounts.setdefault(file, {})[name] = prefixes
    run_before = {}
    for (file, name), names in middleware.items():
        run_before.setdefault(file, {})[name] = names
    return mounts, run_before


def _nest_applications(root, sources):
    """(global prefix, unread reason, versioning, {controller class: module
    path, None when ambiguous}) of each Node package's NestJS application,
    from the setGlobalPrefix, enableVersioning and RouterModule.register
    calls and the @Module controllers of its TypeScript files: one literal
    prefix applies to every route of the package; a controller takes the
    RouterModule path of the modules listing it; anything else makes the
    package's routes unread."""
    settings = {}
    for coverage, content, tree in sources:
        if coverage.language != "typescript" or not any(
            needle in content
            for needle in (
                b"setGlobalPrefix",
                b"enableVersioning",
                b"RouterModule",
                b"controllers",
                b"forRoutes",
            )
        ):
            continue
        package = _node_package(root, coverage.file)
        settings.setdefault(package, []).extend(
            (kind, (coverage.file, *value)) if kind == "middleware" else (kind, value)
            for kind, value in nest_settings(tree, content, coverage.language)
        )
    found = {}
    for package, facts in settings.items():
        reasons = sorted({v for k, v in facts if k == "unread"})
        prefixes = {v for k, v in facts if k == "prefix"}
        versionings = {v for k, v in facts if k == "versioning"}
        module_paths = {}
        for kind, routes in facts:
            if kind == "router":
                for module, path in routes:
                    module_paths.setdefault(module, set()).add(path)
        controllers, opaque = {}, set()
        for kind, value in facts:
            if kind != "module":
                continue
            module, listed = value
            if listed is None:
                opaque.add(module)
                continue
            for controller in listed:
                controllers.setdefault(controller, set()).add(module)
        if any(len(paths) > 1 for paths in module_paths.values()):
            reasons.append("router_module_ambiguous")
        if any(module in module_paths for module in opaque):
            reasons.append("router_module")
        if reasons:
            found[package] = (None, sorted(reasons)[0], None, {})
        elif len(prefixes) > 1:
            found[package] = (None, "global_prefix_ambiguous", None, {})
        elif len(versionings) > 1:
            found[package] = (None, "versioning_ambiguous", None, {})
        else:
            routed = {}
            if module_paths:
                for controller, modules in controllers.items():
                    paths = {
                        next(iter(module_paths[m])) if m in module_paths else ""
                        for m in modules
                    }
                    routed[controller] = paths.pop() if len(paths) == 1 else None
            exclusions = [v for k, v in facts if k == "exclude"]
            found[package] = (
                next(iter(prefixes), None),
                None,
                next(iter(versionings), None),
                routed,
                # Unread exclusions (None) leave every route prefixed.
                None
                if any(e is None for e in exclusions)
                else tuple(p for e in exclusions for p in e),
                # (file, middleware, routes, excluded routes) of each
                # module's forRoutes.
                tuple(v for k, v in facts if k == "middleware"),
            )
    return found


def _go_packages(definitions):
    """Go directory -> (functions, methods) by name, for handler anchoring."""
    packages = {}
    for d in definitions:
        if not d.file.endswith(".go") or d.kind not in ("Function", "Method"):
            continue
        functions, methods = packages.setdefault(d.file.rpartition("/")[0], ({}, {}))
        if d.kind == "Function":
            functions.setdefault(d.symbol, []).append(d.id)
        else:
            methods.setdefault(d.symbol.rpartition(".")[2], []).append(d.id)
    return packages


def _library_calls(root, result, sources):
    """({file: {call span: (client, kind)}} of the JavaScript and TypeScript
    calls messaging.JS_CLIENT_PATTERNS match, an error text or None, and the
    call edges the same run finds). Jelly runs over the analyzed scripts
    only when one names a library the patterns start from or whose objects
    script_queues reads; a failed run leaves the clients to the per-file
    readers and is reported."""
    libraries = {
        pattern.split("<", 1)[1].split(">", 1)[0].encode()
        for pattern, _ in JS_CLIENT_PATTERNS.values()
    } | script_queues.PACKAGES
    if not any(
        coverage.language in ("javascript", "typescript")
        and any(name in content for name in libraries)
        for coverage, content, _ in sources
    ):
        return {}, None, []
    files = js_callgraph.analyzed_scripts(result)
    edges = []
    try:
        matches = js_callgraph.pattern_matches(
            root,
            files,
            js_callgraph.locate_jelly(),
            {i: pattern for i, (pattern, _) in JS_CLIENT_PATTERNS.items()},
            calls=edges,
        )
    except (js_callgraph.JellyUnavailable, RuntimeError, OSError) as error:
        return {}, str(error).splitlines()[0][:300] if str(error) else "failed", []
    except subprocess.TimeoutExpired:
        return {}, "timed out", []
    found = defaultdict(dict)
    for m in matches:
        found[m.file][(m.line - 1, m.column, m.end_line - 1, m.end_column)] = (
            JS_CLIENT_PATTERNS[m.pattern][1]
        )
    return dict(found), None, edges


def _evidence(rule):
    return {"evidence_type": rule.evidence_type, "rule_id": rule.rule_id}


def _environment_evidence(environment_from, rule):
    """The evidence of a link whose text holds the environment values
    ``environment_from`` gives ((variable, file, example)): listed as
    ``environment_from`` ("file VARIABLE"); when an example dotenv file is
    the only one setting one of them, the link takes EXAMPLE_ENVIRONMENT_RULE
    and keeps its own rule as ``site_rule``."""
    if not environment_from:
        return _evidence(rule)
    found = {
        "environment_from": [
            f"{file} {variable}" for variable, file, _ in environment_from
        ]
    }
    if any(example for _, _, example in environment_from):
        return {
            **found,
            "site_rule": rule.rule_id,
            **_evidence(EXAMPLE_ENVIRONMENT_RULE),
        }
    return {**found, **_evidence(rule)}


def _proto_type_graph(
    repo_url,
    grpc,
    grpc_names,
    file_node,
    nodes,
    relationships,
    go_proto_files=(),
    declaration=None,
    symbol_node=None,
    python_modules=(),
    script_protos=(),
    declarations_named=None,
    members=None,
    type_members=None,
):
    """ProtoMessage, ProtoField and ProtoEnum nodes of the compiled .proto
    files, and the rpcs' request and response messages (CARRIES). Copies of
    one type (a .proto vendored into each service) are one node declared in
    each copy; when the copies' fields disagree, the node says so and has no
    fields. The Go types protoc-gen-go generates for them are GENERATED_FROM
    them, and so are the Python modules protoc generates and the
    JavaScript/TypeScript code protoc-gen-js, protobuf-es and ts-proto
    generate. ``type_members(file, line)`` gives the members a language
    plugin reads of the type declared there (``WIRE_NAMES``); the
    GENERATED_FROM edge of a generated type lists those naming a field of
    its message, for the edges from each member to bind
    (rpc/generated_fields). Returns the numbers of CARRIES and
    GENERATED_FROM edges written."""
    from deepthought.analysis.tools.service_contracts.rpc.protoc import ProtoMessage

    def key(item):
        return "message" if isinstance(item, ProtoMessage) else "enum"

    def qualified(kind, full_name):
        return f"{repo_url}::proto::{kind}::{full_name}"

    copies = defaultdict(list)
    for item in grpc.proto_types:
        copies[(key(item), item.full_name)].append(item)
    labels = {"message": ["ProtoMessage"], "enum": ["ProtoEnum"]}
    # The fields of each message whose copies agree, and the generated
    # types (generator, file, symbol) of each.
    fields_of = {}
    typed = defaultdict(set)

    def edge(kind, source_labels, source, target_labels, target, rule, extra=None):
        relationships.append(
            RelationshipData(
                kind,
                source_labels,
                {"qualified_name": source, "repo_url": repo_url},
                target_labels,
                {"qualified_name": target, "repo_url": repo_url},
                {**(extra or {}), **_evidence(rule)},
            )
        )

    def signature(item):
        if key(item) == "enum":
            return tuple((n, v) for n, v, _ in item.values)
        return tuple(
            (f.name, f.number, f.type, f.kind, f.label, f.map_key, f.oneof)
            for f in item.fields
        )

    for (kind, full_name), declared in sorted(copies.items()):
        declared.sort(key=lambda item: (item.file, item.line))
        first = declared[0]
        name = qualified(kind, full_name)
        agree = len({signature(item) for item in declared}) == 1
        properties = {
            "qualified_name": name,
            "repo_url": repo_url,
            "name": full_name.rsplit(".", 1)[-1],
            "display_name": full_name,
            "full_name": full_name,
            "package": first.package,
            "file_path": first.file,
            "line": first.line,
            "declared_in": [f"{item.file}:{item.line}" for item in declared],
            **({"parent": first.parent} if first.parent else {}),
        }
        if kind == "enum" and agree:
            properties["values"] = [f"{n}={v}" for n, v, _ in first.values]
        if not agree:
            properties["copies_disagree"] = True
        nodes.append(NodeData(labels[kind], properties))
        for item in declared:
            if item.parent is None:
                edge(
                    "DECLARES",
                    *file_node(item.file),
                    labels[kind],
                    name,
                    PROTO_TYPE_RULE,
                    {"line": item.line},
                )
        if first.parent is not None:
            edge(
                "CONTAINS",
                ["ProtoMessage"],
                qualified("message", first.parent),
                labels[kind],
                name,
                PROTO_TYPE_RULE,
            )
        if kind != "message" or not agree:
            continue
        fields_of[full_name] = first.fields
        for field in first.fields:
            field_name = f"{name}::field::{field.name}"
            nodes.append(
                NodeData(
                    ["ProtoField"],
                    {
                        "qualified_name": field_name,
                        "repo_url": repo_url,
                        "name": field.name,
                        "display_name": f"{full_name}.{field.name}",
                        "message": full_name,
                        "number": field.number,
                        "type": field.type,
                        "type_kind": field.kind,
                        "json_name": field.json_name,
                        # The Go field protoc-gen-go generates for it, in
                        # the Go type GENERATED_FROM the message (Go fields
                        # come from SCIP, after this tool).
                        "go_name": _go_camel(field.name),
                        "file_path": first.file,
                        "line": field.line,
                        **({"label": field.label} if field.label else {}),
                        **({"map_key": field.map_key} if field.map_key else {}),
                        **({"oneof": field.oneof} if field.oneof else {}),
                        **({"deprecated": True} if field.deprecated else {}),
                    },
                )
            )
            edge(
                "HAS_FIELD",
                ["ProtoMessage"],
                name,
                ["ProtoField"],
                field_name,
                PROTO_TYPE_RULE,
                {"number": field.number},
            )
            if field.kind != "scalar" and (field.kind, field.type) in copies:
                edge(
                    "USES_TYPE",
                    ["ProtoField"],
                    field_name,
                    labels[field.kind],
                    qualified(field.kind, field.type),
                    PROTO_FIELD_TYPE_RULE,
                )
    carried = 0
    for (service, method), declared in sorted(grpc.index.methods.items()):
        for direction, values in (
            ("request", {m.request for m in declared}),
            ("response", {m.response for m in declared}),
        ):
            if len(values) != 1 or None in values:
                continue
            message = values.pop()
            if ("message", message) not in copies:
                continue
            carried += 1
            edge(
                "CARRIES",
                ["GrpcMethod", "Contract"],
                grpc_names[(service, method)],
                ["ProtoMessage"],
                qualified("message", message),
                PROTO_RPC_MESSAGE_RULE,
                {"direction": direction},
            )
    # Go: protoc-gen-go's TypeBuilder lists, for its file's descriptor, the
    # Go type of each enum and message; a type whose descriptor the
    # repository's .proto files also declare is generated from it.
    from deepthought.analysis.tools.service_contracts.rpc.protoc import flattened_types

    generated = 0
    seen = set()

    def field_members(kind, full_name, file, line):
        """The members of the generated type declared on ``line`` of
        ``file`` that name a field of the message (edge properties)."""
        if kind != "message" or type_members is None:
            return {}
        found = _generated_members(
            type_members(file, line), fields_of.get(full_name, ())
        )
        return {"file_path": file, **found} if found else {}

    for item in go_proto_files:
        names = flattened_types(item.descriptor, item.enums, item.messages)
        if names is None:
            continue
        for position, full_name in enumerate(names):
            go_type = item.types[position] if position < len(item.types) else None
            kind = "enum" if position < item.enums else "message"
            if go_type is None or (kind, full_name) not in copies:
                continue
            file, line, name = go_type
            definition_id = declaration(file, name, line)
            if definition_id is None or (definition_id, full_name) in seen:
                continue
            seen.add((definition_id, full_name))
            generated += 1
            edge(
                "GENERATED_FROM",
                *symbol_node(definition_id),
                labels[kind],
                qualified(kind, full_name),
                PROTO_GO_TYPE_RULE,
                {
                    "file_path": file,
                    "line": line,
                    **field_members(kind, full_name, file, line),
                },
            )
    # Python: a module protoc's Python generator writes registers its
    # file's serialized descriptor; the module is generated from each type
    # that descriptor declares.
    from deepthought.analysis.tools.service_contracts.rpc.protoc import declared_types

    for file, descriptors in python_modules:
        for serialized in descriptors:
            for kind, full_name in declared_types(serialized):
                if (kind, full_name) not in copies or (file, full_name) in seen:
                    continue
                seen.add((file, full_name))
                generated += 1
                edge(
                    "GENERATED_FROM",
                    *file_node(file),
                    labels[kind],
                    qualified(kind, full_name),
                    PROTO_PY_MODULE_RULE,
                )
    # JavaScript/TypeScript (tsfacts' protoFacts).
    import base64
    import binascii

    from deepthought.analysis.tools.service_contracts.rpc.protoc import indexed_type

    def link(source, kind, full_name, rule, extra=None):
        nonlocal generated
        if (kind, full_name) not in copies or (source[1], full_name) in seen:
            return
        seen.add((source[1], full_name))
        generated += 1
        edge(
            "GENERATED_FROM",
            *source,
            labels[kind],
            qualified(kind, full_name),
            rule,
            extra,
        )

    def symbol(file, name, line):
        definition_id = declaration(file, name, line)
        return None if definition_id is None else symbol_node(definition_id)

    descriptors = {}
    for file, item in script_protos:
        if "descriptor" in item:
            try:
                # protobuf-es writes the base64 without its padding.
                text = item["descriptor"]
                data = base64.b64decode(text + "=" * (-len(text) % 4), validate=True)
            except (binascii.Error, ValueError):
                continue
            descriptors[(file, item["name"], item["line"])] = data
    for file, item in script_protos:
        generator = item["generator"]
        if generator == "protoc-gen-js":
            link(file_node(file), "message", item["full"], PROTO_JS_MODULE_RULE)
            if file.endswith(".js") and ("message", item["full"]) in copies:
                package = copies[("message", item["full"])][0].package
                written = item["full"][len(package) + 1 :] if package else item["full"]
                typed[item["full"]].add(("js", file[:-3] + ".d.ts", written))
            link(file_node(file), "enum", item["full"], PROTO_JS_MODULE_RULE)
        elif generator == "protobuf-es" and "full" in item:
            found = symbol(item.get("file", file), item["name"], item["line"])
            if found is not None:
                link(
                    found,
                    item["kind"],
                    item["full"],
                    PROTO_ES_TYPE_RULE,
                    field_members(
                        item["kind"],
                        item["full"],
                        item.get("file", file),
                        item["line"],
                    ),
                )
        elif generator == "protobuf-es" and "path" in item:
            owner = item["owner"]
            data = descriptors.get((owner["file"], owner["name"], owner["line"]))
            full_name = (
                None if data is None else indexed_type(data, item["kind"], item["path"])
            )
            if full_name is None:
                continue
            # The XSchema const is no graph symbol; GenMessage<X> / GenEnum<X>
            # names the generated type it describes.
            target = item.get("type")
            found = target and symbol(target["file"], target["name"], target["line"])
            if found:
                link(
                    found,
                    item["kind"],
                    full_name,
                    PROTO_ES_TYPE_RULE,
                    field_members(
                        item["kind"], full_name, target["file"], target["line"]
                    ),
                )
        elif generator == "ts-proto":
            package = item["package"]
            for kind, full_name in sorted(copies):
                if copies[(kind, full_name)][0].package != package:
                    continue
                written = full_name[len(package) + 1 :] if package else full_name
                for definition_id, line in declarations_named(
                    file, written.replace(".", "_")
                ):
                    link(
                        symbol_node(definition_id),
                        kind,
                        full_name,
                        PROTO_TS_PROTO_RULE,
                        field_members(kind, full_name, file, line),
                    )
    # Each message field: the protoc-gen-js accessors named after it (the
    # members of other generated types are bound from their type's edge).
    if members is not None:
        done = set()
        for full_name, generated_types in sorted(typed.items()):
            for field in fields_of.get(full_name, ()):
                field_name = f"{qualified('message', full_name)}::field::{field.name}"
                for _, file, owner in sorted(generated_types):
                    for member in _proto_field_members(owner, field):
                        for definition_id in members(file, member):
                            if (definition_id, field_name) in done:
                                continue
                            done.add((definition_id, field_name))
                            edge(
                                "GENERATED_FROM",
                                *symbol_node(definition_id),
                                ["ProtoField"],
                                field_name,
                                PROTO_FIELD_MEMBER_RULE,
                            )
    return carried, generated


def _go_camel(name):
    """protoc-gen-go's GoCamelCase of a field name."""
    out = []
    i = 0
    while i < len(name):
        c = name[i]
        if c == "." and i + 1 < len(name) and name[i + 1].islower():
            pass
        elif c == ".":
            out.append("_")
        elif c == "_" and (i == 0 or name[i - 1] == "."):
            out.append("X")
        elif c == "_" and i + 1 < len(name) and name[i + 1].islower():
            pass
        elif c.isdigit():
            out.append(c)
        else:
            out.append(c.upper() if "a" <= c <= "z" else c)
            while i + 1 < len(name) and "a" <= name[i + 1] <= "z":
                i += 1
                out.append(name[i])
        i += 1
    return "".join(out)


def _js_upper(name):
    """protoc-gen-js's upper camel case of a field name: an underscore
    drops and capitalises the next letter."""
    out, upper = [], True
    for c in name:
        if c == "_":
            upper = True
            continue
        out.append(c.upper() if upper else c)
        upper = False
    return "".join(out)


def _proto_field_members(owner, field):
    """The accessors protoc-gen-js's .d.ts declares on ``owner`` for
    ``field``."""
    suffix = "Map" if field.map_key else "List" if field.label == "repeated" else ""
    name = _js_upper(field.name) + suffix
    return [f"{owner}.get{name}", f"{owner}.set{name}"]


@register_tool
class ServiceContractTool(AnalysisTool):
    def __init__(self, repo_path):
        super().__init__(repo_path)
        self.last_facts = None
        self.last_grpc = None

    def _get_metadata(self):
        return ToolMetadata(
            name="service-contracts",
            version=__version__,
            capabilities={ToolCapability.DEPENDENCY_ANALYSIS},
            supported_languages=set(SUPPORTED_LANGUAGES),
            requires_binary=False,
            binary_name=None,
            performance_class="unmeasured",
        )

    async def check_availability(self):
        return importlib.util.find_spec("tree_sitter") is not None and any(
            importlib.util.find_spec(f"tree_sitter_{name}") is not None
            for name in ("go", "java", "javascript", "python", "typescript")
        )

    async def analyze(
        self,
        repo_url,
        languages=None,
        file_patterns=None,
        skip_patterns=None,
        scip_indexes=(),
        packages_directory=None,
    ):
        """``scip_indexes`` are pairs of an ingested SCIP index and its
        receipt digest, as the tree-sitter tool takes them: the names in a
        FastAPI handler's annotations resolve through them to the types its
        route carries. ``packages_directory`` is where the run installs the
        workspace's JavaScript and TypeScript packages once (the SCIP
        indexers' install, ``dependencies.prepare_once``): the TypeScript
        compiler's facts are read with them installed."""
        self._packages_directory = packages_directory
        # The TypeScript compiler's values serve the folders of this run.
        with contextlib.ExitStack() as stack:
            self._compiler_stack = stack
            try:
                return await self._analyze(
                    repo_url, languages, file_patterns, skip_patterns, scip_indexes
                )
            finally:
                # The per-file facts read serve the next run (a save).
                keep_file_facts()
                # Answers worked out per tree hold the trees.
                forget_tree_answers()

    async def _analyze(
        self, repo_url, languages, file_patterns, skip_patterns, scip_indexes=()
    ):
        started = time.monotonic()
        selected = tuple(
            sorted(
                set(SUPPORTED_LANGUAGES)
                & set(SUPPORTED_LANGUAGES if languages is None else languages)
            )
        )
        if not selected:
            raise ValueError(
                "service-contracts reads " + ", ".join(SUPPORTED_LANGUAGES) + " only"
            )
        result = analyze_repository(
            self.repo_path,
            repository_id=repo_url,
            languages=selected,
            include=("*",) if file_patterns is None else tuple(file_patterns),
            exclude=() if skip_patterns is None else tuple(skip_patterns),
        )
        root = self.repo_path.resolve()
        # JavaScript and TypeScript imports resolve through the compiler.
        result = ts_modules.with_compiler_modules(result, root)
        # A syntax error in source the language's own parser accepts is the
        # grammar's gap, not broken source.
        result, gaps = grammar_gaps.settled(result, root)
        routes, requests, unread = [], [], []
        endpoints, messaging_unread, stream_sites = [], [], []
        # Redis pub/sub calls the TypeScript checker resolves after the loop.
        redis_candidates, redis_packages = [], {}
        datastore_declared = []
        error_code_sites = []
        datastore_candidates, datastore_packages = [], {}
        python_datastore_candidates = []
        python_datastore_constructions = []
        datastore_constructions = []
        graphql_resolvers = []
        graphql_declared = []
        resolver_map_packages = {}
        resolver_references = []
        partial_scripts = []
        graphql_requests = []
        graphql_documents = {}
        sql_documents = {}
        # Files no language tool reads that a suspect site names.
        listed_documents = {}
        client_packages = {}
        server_packages = {}
        changed = []
        config = SpringConfig(root)
        parsers = {}
        packages = _go_packages(result.definitions)
        test_files = 0
        grpc_sources = []
        sources = []
        # Test files give only client calls, marked test_source, and no
        # repository-wide facts (constants, mounts, prefixes).
        test_sources = []

        # The operations of the repository's OpenAPI documents, read when a
        # file first needs them.
        @functools.cache
        def spec_operations():
            return openapi_specs.operations(
                root, _config_paths(root, openapi_specs.is_candidate)
            )

        for coverage in result.coverage:
            if coverage.status != "analyzed":
                if (
                    coverage.status == "partial"
                    and coverage.language in ("javascript", "typescript")
                    and not _is_test_source(coverage.file)
                ):
                    partial_scripts.append(coverage.file)
                continue
            test = _is_test_source(coverage.file)
            test_files += test
            try:
                content = (root / coverage.file).read_bytes()
            except OSError:
                changed.append(coverage.file)
                continue
            if sha256(content).hexdigest() != coverage.digest:
                changed.append(coverage.file)
                continue
            # A Vue component is read as its script blocks.
            suffix, content = script_source(coverage.file, content)
            grpc_sources.append((coverage.file, coverage.language, content))
            key = (coverage.language, suffix if suffix == ".tsx" else "")
            if key not in parsers:
                parsers[key] = make_parser(coverage.language, suffix)
            (test_sources if test else sources).append(
                (coverage, content, parsers[key].parse(content))
            )
        # The TypeScript compiler's facts and Jelly's client calls need only
        # the sources: their programs run while the readers below go on.
        scripts_early = Background(
            _script_constants,
            root,
            sources,
            getattr(self, "_packages_directory", None),
        )
        library_calls_early = Background(_library_calls, root, result, sources)
        # Java constants other classes name (Queues.NAME), by qualified class;
        # a class declared in two files gives none.
        constants, seen = {}, set()
        for coverage, content, tree in sources:
            if coverage.language != "java":
                continue
            for qualified, fields in java_constants(tree, content).items():
                if qualified in seen:
                    constants.pop(qualified, None)
                else:
                    seen.add(qualified)
                    constants[qualified] = fields
        # Arguments of every `new` of a Java class, for the fields its
        # constructors set from their parameters.
        constructions = {}
        for coverage, content, tree in sources:
            if coverage.language == "java" and b"new " in content:
                for qualified, calls in java_constructions(
                    tree, content, constants
                ).items():
                    constructions.setdefault(qualified, []).extend(calls)
        # Base addresses of C# typed HttpClients.
        csharp = [
            (coverage.file, tree, content)
            for coverage, content, tree in sources
            if coverage.language == "csharp"
        ]
        csharp_usings = global_usings(
            root, (c for c in csharp if b"global using" in c[2])
        )
        client_bases = typed_client_bases(
            typed_client_registrations(
                c
                for c in csharp
                if re.search(rb"AddHttpClient|AddRefitClient|RestService", c[2])
            ),
            [
                d.symbol
                for d in result.definitions
                if d.kind in ("Class", "Struct", "Record", "Interface")
                and d.file.endswith(".cs")
            ],
            csharp_usings,
        )
        # Spring interfaces openapi-generator makes from specs at build time.
        # Java API classes it makes for clients, and the modules that set a
        # client's base URL at run time (ApiClient.setBasePath / setServers).
        generated, generated_clients, openapi_unread = (
            generated_apis(root)
            if any(c.language == "java" for c, _, _ in sources)
            else ({}, {}, [])
        )
        base_set = {
            _module_root(root, coverage.file)
            for coverage, content, _ in sources
            if coverage.language == "java"
            and generated_clients
            and re.search(rb"\.(setBasePath|setServers|setServerIndex)\(", content)
        }
        # A module whose Java code calls setExchange has no fixed template
        # exchange; otherwise it is spring.rabbitmq.template.exchange, or the
        # default exchange "" when that key is not set.
        exchange_set = {
            _module_root(root, coverage.file)
            for coverage, content, _ in sources
            if coverage.language == "java" and b"setExchange(" in content
        }

        def template_exchange(file):
            module = _module_root(root, file)
            if module is None or module in exchange_set:
                return None
            configured = config.values(file, "spring.rabbitmq.template.exchange")
            if not configured:
                return ""
            if len(configured) == 1 and "${" not in configured[0]:
                return configured[0]
            return None

        # Each module's STOMP application destination prefixes: none ("")
        # when no file sets them, unknown (None) when they are not literal or
        # set in more than one place.
        prefix_lists = {}
        for coverage, content, tree in sources:
            if (
                coverage.language == "java"
                and b"setApplicationDestinationPrefixes" in content
            ):
                found = stomp_prefixes(tree, content, constants)
                if found is not None:
                    prefix_lists.setdefault(
                        _module_root(root, coverage.file), []
                    ).append(found)

        def application_prefixes(file):
            lists = prefix_lists.get(_module_root(root, file))
            if not lists:
                return [""]
            if len(lists) > 1 or any(PLACEHOLDER in p for p in lists[0]):
                return None
            return lists[0]

        indexed = ScipReferences(
            result, scip_indexes, root, tests=[c.file for c, _, _ in test_sources]
        )
        typed_routers = _typed_python_routers(indexed, sources)
        script_route_of = _script_route_resolver(indexed)
        fastify = FastifyPlugins(sources, indexed, resolve_script_module, root=root)
        client_of = _client_resolver(indexed)
        composer = {}
        symfony_clients = {}
        php_wrappers = _php_wrapper_calls(sources)
        (
            go_messaging,
            go_gopath,
            go_handler_calls,
            (go_found_routes, go_route_unread, go_mux_handlers),
            go_passes,
            go_fiber_next,
            go_structs,
            go_proto_files,
            go_environment_reads,
            (datastore_uses, datastore_addresses),
            go_config_reads,
            (go_jsonrpc_requests, go_jsonrpc_handles),
            go_metadata,
            go_listens,
            (
                go_config_values,
                go_constant_values,
                go_env_values,
                go_field_params,
                go_constant_items,
                go_method_returns,
            ),
            go_argument_methods,
            go_dispatches,
            go_fills,
        ) = _go_messaging_facts(root, sources)
        config_reads = [
            (r.file, r.line, r.column, r.path, "go") for r in go_config_reads
        ]
        # Environment variables the code reads.
        environment_found = list(go_environment_reads)
        environment_tests = {c.file for c, _, _ in test_sources}
        environment_helpers = []
        python_trees = {}
        environment_aliases = environment_reads.python_environment_aliases(
            (c.file, tree, content)
            for c, content, tree in [*sources, *test_sources]
            if c.language == "python"
        )
        for coverage, content, tree in [*sources, *test_sources]:
            if coverage.language == "python":
                python_trees[coverage.file] = (tree, content)
                environment_found += environment_reads.python_reads(
                    coverage.file,
                    tree,
                    content,
                    environment_helpers,
                    environment_aliases,
                )
        if environment_helpers:
            environment_found += environment_reads.python_helper_reads(
                environment_helpers, indexed, python_trees
            )
        environment_found += environment_reads.indexed_library_reads(
            scip_indexes,
            {
                c.file: content
                for c, content, _ in sources
                if c.language in ("python", "javascript", "typescript")
            },
        )
        # Go handler declarations by (file, line) of their name.
        go_declarations = defaultdict(list)
        for definition in result.definitions:
            if definition.file.endswith(".go") and definition.kind in (
                "Function",
                "Method",
            ):
                go_declarations[(definition.file, definition.line)].append(
                    definition.id
                )
        go_routes = defaultdict(dict)
        # The declarations run as middleware before each route's handler, by
        # the (file, line, column) of the route call.
        route_middleware = {}
        # The first parameter of each Go route's func literal handler, by the
        # (file, line, column) of the route call.
        go_literals = {}
        go_definitions = {d.id: d for d in result.definitions}
        for route in go_found_routes:
            function, literal = route.handler, route.literal
            chosen = (
                _fiber_endpoint(
                    route.candidates, go_fiber_next, go_declarations, go_definitions
                )
                if route.candidates
                else None
            )
            if chosen is not None:
                function, literal = chosen
            if literal is not None and literal[1] == route.file:
                go_literals[(route.file, route.line, route.column)] = literal
            handler = None
            if function is not None:
                ids = go_declarations.get(function[1:3], [])
                handler = ids[0] if len(ids) == 1 else None
            middleware = []
            for reference in route.middleware:
                ids = go_declarations.get(reference[1:3], [])
                if len(ids) == 1 and ids[0] != handler and ids[0] not in middleware:
                    middleware.append(ids[0])
            if middleware:
                route_middleware[(route.file, route.line, route.column)] = tuple(
                    middleware
                )
            go_routes[route.file][(route.line, route.column, route.method)] = (
                route,
                handler,
            )
        mux_handlers = defaultdict(dict)
        for (file, line, column), reference in go_mux_handlers.items():
            ids = go_declarations.get(reference[1:3], [])
            if len(ids) == 1:
                mux_handlers[file][(line, column)] = ids[0]
        unread.extend(
            Unread(file, line, "route", reason)
            for file, line, reason in go_route_unread
        )
        # Routes framework plugins read with what other files declare (the
        # routers mounting them): each reader prepares over the project.
        project_readers = []
        for languages, prepare in project_route_readers():
            read = prepare(
                root,
                [source for source in sources if source[0].language in languages],
            )
            if read is not None:
                project_readers.append((languages, read))
        trpc = None
        if any(
            b"@trpc/" in content
            for c, content, _ in sources
            if c.language in ("javascript", "typescript")
        ):
            trpc = _trpc_reader(root, sources)
        laravel_prefixes = _laravel_route_prefixes(root, sources, composer)
        deployments = Deployments(deployed_units(root))
        # The dotenv files beside code no deployment runs (dotenv_files).
        dotenv = Deployments(dotenv_units(root))

        def environment_of(file):
            """The text an environment variable read holds where ``file``
            runs (environment_reads.environment_value)."""
            units = with_dotenv(deployments.running(file), dotenv.running(file))
            return lambda name, fallback, case_sensitive=True: (
                environment_reads.environment_value(
                    name, fallback, units, case_sensitive
                )
            )

        config_documents = ConfigDocuments(root)
        # (key path, document, text) of the configuration values the
        # messaging site being read uses (FileConfig, GoValueReads).
        config_used = []

        def route_config_value(key, file):
            """The one text the configuration documents nearest ``file`` set
            at ``key``, noted as used; else PLACEHOLDER."""
            found = config_documents.values(key, file)
            texts = {v.value for v in found}
            if len(texts) != 1:
                return PLACEHOLDER
            text = texts.pop()
            config_used.extend((key, v.file, text) for v in found)
            return text

        # Go router paths read from configuration or the environment at
        # startup take the values where their files run.
        for entries in go_routes.values():
            for place, (route, handler) in entries.items():
                if route.reads:
                    entries[place] = (
                        dataclasses.replace(
                            route,
                            paths=go_routes_module.resolve_reads(
                                route, route_config_value, environment_of
                            ),
                        ),
                        handler,
                    )
        config_reads_of, constants_of = {}, {}
        for read in go_config_values:
            # The longest chain starting at a place: the expression there.
            known = config_reads_of.setdefault(read.file, {})
            place = (read.line, read.column)
            if place not in known or len(read.path) > len(known[place]):
                known[place] = read.path
        for file, line, column, text in go_constant_values:
            constants_of.setdefault(file, {})[(line, column)] = text
        for file, line, column, items in go_constant_items:
            constants_of.setdefault(file, {})[(line, column)] = ConstantItems(items)
        returns_of = {}
        for file, line, column, method in go_method_returns:
            if method is not None:
                returns_of.setdefault(file, {})[(line, column)] = method[1:]
        field_params_of = {}
        for file, line, column, constructor, index in go_field_params:
            if constructor is not None:
                field_params_of.setdefault(file, {})[(line, column)] = (
                    constructor[1:],
                    index,
                )
        go_trees = {
            c.file: tree
            for c, _, tree in [*sources, *test_sources]
            if c.language == "go"
        }
        go_contents = {
            c.file: content
            for c, content, _ in [*sources, *test_sources]
            if c.language == "go"
        }
        # {function node id: file} of the constructors a field read folds
        # through, for the calls of them (calls_of).
        function_files = {}
        environment_reads_of = {}
        for file, line, column, name, fallback, call in go_env_values:
            environment_reads_of.setdefault(file, {})[(line, column, call)] = (
                name,
                fallback,
            )
        # Lists of (content, reader): files with the same bytes each keep
        # their own (folding._pairs).
        go_config_readers = [
            (
                content,
                GoValueReads(
                    config_documents,
                    c.file,
                    config_reads_of.get(c.file, {}),
                    constants_of.get(c.file, {}),
                    config_used,
                    environment_reads_of.get(c.file, {}),
                    environment_of(c.file),
                    field_params_of.get(c.file, {}),
                    go_trees,
                    function_files,
                    returns_of.get(c.file, {}),
                    go_contents,
                ),
            )
            for c, content, _ in [*sources, *test_sources]
            if c.language == "go"
            and (
                c.file in config_reads_of
                or c.file in constants_of
                or c.file in environment_reads_of
                or c.file in field_params_of
                or c.file in returns_of
            )
        ]

        python_modules = ModuleConstants(
            indexed,
            {
                c.file: (tree, content)
                for c, content, tree in sources
                if c.language == "python"
            },
        )

        def deployed_spelling(file, name):
            """A variable a settings class reads without case, as the
            deployments running ``file`` spell it, else in upper case."""
            spelled = {
                key
                for unit in deployments.running(file)
                for key, _ in unit.environment
                if key.lower() == name.lower()
            }
            return spelled.pop() if len(spelled) == 1 else name.upper()

        environment_found += python_modules.settings_reads(deployed_spelling)

        python_constants = [
            (content, python_modules)
            for c, content, tree in [*sources, *test_sources]
            if c.language == "python"
        ]
        # Calls of the repository's own one-return script functions (a URL
        # helper) fold to what the function returns.
        script_returns = ScriptReturns(
            indexed,
            {
                c.file: (c.language, tree, content)
                for c, content, tree in [*sources, *test_sources]
                if c.language in ("javascript", "typescript")
            },
        )
        script_constants = [
            (content, script_returns) for content in script_returns.file_of_contents()
        ]
        # Values Python code reads from a configuration document it loads
        # (yaml.safe_load, json.load, tomllib.load of a fixed file).
        python_config = PythonConfigReads(
            config_documents,
            indexed,
            {
                c.file: (tree, content)
                for c, content, tree in [*sources, *test_sources]
                if c.language == "python"
            },
            config_used,
        )
        python_config_readers = [
            (content, python_config) for content, _ in python_constants
        ]

        def environment_scope(file, language, tree, content):
            """Folders of the file fold its environment variable reads to
            the values the deployments running it give, and (Python) the
            constants it imports to the values their modules give (message
            and job destinations)."""
            if language == "go":
                # A configuration value a caller passes is read in the
                # calling file.
                return config_values(go_config_readers)
            if language not in ("python", "javascript", "typescript"):
                return contextlib.nullcontext()
            scope = contextlib.ExitStack()
            builders = url_builders()
            if builders and indexed.covers(file):
                scope.enter_context(
                    folded_url_builders(
                        {content: _UrlBuilderCalls(indexed, file, builders)}
                    )
                )
            if language == "python":
                # Every Python file's: a value folded through the calls of
                # a function (indexed_calls) is read in the calling file.
                scope.enter_context(module_constants(python_constants))
                scope.enter_context(config_values(python_config_readers))
            else:
                scope.enter_context(module_constants(script_constants))
            compiled = scripts is not None and file in scripts.compiler.environment
            if language == "python" or (
                b"environ" in content
                or b"getenv" in content
                or b".env" in content
                or compiled
            ):
                scope.enter_context(
                    environment_values(
                        {
                            content: environment_reads.EnvironmentValues(
                                language,
                                tree.root_node,
                                content,
                                environment_of(file),
                                file,
                                environment_aliases,
                            )
                        }
                    )
                )
            return scope

        # A file a value folds through (a caller of the function holding the
        # site) reads the environment of the deployments running it.
        environment_files = {
            id(content): (c.file, c.language, tree, content)
            for c, content, tree in [*sources, *test_sources]
            if c.language in ("python", "javascript", "typescript")
        }
        environment_readers_made = {}

        def environment_reader(content):
            key = id(content)
            if key not in environment_readers_made:
                found = environment_files.get(key)
                environment_readers_made[key] = (
                    None
                    if found is None or found[3] is not content
                    else environment_reads.EnvironmentValues(
                        found[1],
                        found[2].root_node,
                        content,
                        environment_of(found[0]),
                        found[0],
                        environment_aliases,
                    )
                )
            return environment_readers_made[key]

        self._compiler_stack.enter_context(environment_readers(environment_reader))
        # Environment values texts folded once hold (environment_from).
        self._compiler_stack.enter_context(environment_memory())

        scripts = scripts_early.result()
        script_files = {
            c.file: (tree, content)
            for c, content, tree in [*sources, *test_sources]
            if c.language in ("javascript", "typescript")
        }

        def resolve_script(file, specifier):
            """The file a module specifier names: the compiler's resolution,
            else a relative path."""
            compiled = (
                scripts.compiler.modules.get((file, specifier))
                if scripts is not None
                else None
            )
            return compiled or resolve_script_module(file, specifier, script_files)

        ts_rest = TsRest(script_files, indexed, resolve_script)
        library_calls, library_failure, script_edges = library_calls_early.result()
        if scripts is not None:
            self._compiler_stack.enter_context(
                compiler_values(
                    [
                        (content, scripts.compiler.values.get(file, {}))
                        for file, (_, content, _) in scripts.sources.items()
                    ],
                    [
                        (content, scripts.compiler.environment[file])
                        for file, (_, content, _) in scripts.sources.items()
                        if file in scripts.compiler.environment
                    ],
                )
            )
        if scripts is not None and scripts.compiler.settings:
            # Configuration package settings (node-config, convict) fold
            # wherever their files' values are read, as the deployments
            # running each file set the variables they read.
            node_config = NodeConfig(root)
            self._compiler_stack.enter_context(
                config_values(
                    [
                        (
                            content,
                            ScriptSettings(
                                node_config,
                                file,
                                scripts.compiler.settings[file],
                                environment_of(file),
                                config_used,
                            ),
                        )
                        for file, (_, content, _) in scripts.sources.items()
                        if file in scripts.compiler.settings
                    ]
                )
            )
        # NestJS settings, read once a prefix taken from a configuration
        # package's setting folds.
        nest = _nest_applications(root, sources)
        # Mount prefixes fold where each file runs: a prefix the code reads
        # from the environment takes the deployments' value or its default.
        python_mounts, python_routers_found, python_parameters = _python_mounts(
            sources, typed_routers, environment_scope
        )
        python_router_of = _python_router_resolver(indexed, python_routers_found)
        script_mounts, mount_middleware = _express_mounts(sources, indexed, scripts)
        python_mounts.update(script_mounts)
        ts_rest.mounts = python_mounts
        axios_exported = {}

        def axios_imported(file):
            """{local name: base URL} of the axios instances and
            openapi-fetch clients ``file`` imports from repository modules."""
            if scripts is None or file not in scripts.sources:
                return None
            tree, content, _ = scripts.sources[file]
            if b"import" not in content:
                return None

            def exports_of(specifier):
                target = scripts.resolve(file, specifier)
                if target is None or target not in scripts.sources:
                    return {}
                if target not in axios_exported:
                    t, c, language = scripts.sources[target]
                    if b"axios" in c or b"openapi-fetch" in c:
                        # The client's base URL reads the environment in
                        # its own module (``VITE_API_URL || "/api"``).
                        with (
                            environment_scope(target, language, t, c),
                            environment_sources() as noted,
                        ):
                            axios_exported[target] = axios_exports(
                                t, c, language, scripts.externals(target)
                            )
                        for base in axios_exported[target].values():
                            if isinstance(base, str):
                                remember_environment(base, noted)
                    else:
                        axios_exported[target] = {}
                return axios_exported[target]

            return axios_imports(tree, content, exports_of)

        calls = ScriptCalls(scripts) if scripts is not None else None
        indexed_calls = {
            language: IndexedCalls(
                indexed,
                {
                    c.file: (tree, content)
                    for c, content, tree in [*sources, *test_sources]
                    if c.language == language
                },
                tests=[c.file for c, _, _ in test_sources],
                language=language,
                dynamic=(
                    functools.partial(_go_dynamic_callers, root, result)
                    if language == "go"
                    else None
                ),
                argument_methods=(
                    lambda file, line, column: go_argument_methods.get(
                        (file, line, column)
                    )
                )
                if language == "go"
                else None,
                function_files=function_files if language == "go" else None,
            )
            for language in ("python", "go")
        }
        # JavaScript and TypeScript calls the index resolves to a method,
        # from any class (an injected repository's method) or instance
        # (``client.get(...)``): ScriptCalls finds this.method(...) of the
        # method's own class itself and takes the rest from here.
        script_indexed_calls = IndexedCalls(
            indexed,
            {
                c.file: (tree, content)
                for c, content, tree in [*sources, *test_sources]
                if c.language in ("javascript", "typescript")
            },
            tests=[c.file for c, _, _ in test_sources],
            language="typescript",
        )
        if calls is not None:
            calls.indexed = script_indexed_calls
            script_indexed_calls.bases = calls.bases

        def script_calls_of(file):
            """calls_of for fold_through_calls in a script ``file``: the
            compiler's calls, else, for a method, the indexed ones."""

            def found(name, method=None):
                if method is not None and method.type in (
                    "class_declaration",
                    "abstract_class_declaration",
                    "class",
                ):
                    # A class whose members its subclasses give.
                    if calls is None or file not in scripts.sources:
                        return script_indexed_calls.calls(file, method)
                    return calls.calls(file, name, method)
                values = (
                    calls.calls(file, name, method)
                    if calls is not None and file in scripts.sources
                    else []
                )
                if not values and method is not None:
                    values = script_indexed_calls.calls(file, method)
                return values

            return found

        indexed_queues = (
            script_jobs.IndexedQueues(
                {
                    c.file: (tree, content)
                    for c, content, tree in [*sources, *test_sources]
                    if c.language in ("javascript", "typescript")
                },
                indexed,
                {c.file: c.language for c, _, _ in [*sources, *test_sources]},
                lambda file: (
                    scripts.externals(file)
                    if scripts is not None and file in scripts.sources
                    else None
                ),
            )
            if indexed is not None
            else None
        )

        if indexed_queues is not None:
            indexed_queues.origins.add_calls(script_edges)

        for coverage, content, tree in [*sources, *test_sources]:
            if coverage.language in ("javascript", "typescript"):
                known_script = scripts is not None and coverage.file in scripts.sources
                environment_found += environment_reads.javascript_reads(
                    coverage.file,
                    coverage.language,
                    tree,
                    content,
                    calls_of=(
                        functools.partial(calls.calls, coverage.file)
                        if calls is not None and known_script
                        else None
                    ),
                    externals=scripts.externals(coverage.file)
                    if known_script
                    else None,
                )
        tests = {coverage.file for coverage, _, _ in test_sources}
        for coverage, content, tree in sources + test_sources:
            # Routes that framework plugins read from one file's syntax.
            file_routes, file_unread = [], []
            for languages, read in file_route_readers():
                if coverage.language in languages:
                    found_routes, found_unread = read(
                        tree, content, repo_url, coverage.file, result.definitions
                    )
                    file_routes.extend(found_routes)
                    file_unread.extend(found_unread)
            if coverage.language == "csharp":
                found = (
                    [],
                    extract_csharp_requests(
                        tree,
                        content,
                        repo_url,
                        coverage.file,
                        result.definitions,
                        client_bases,
                    )
                    + (
                        extract_refit_requests(
                            tree,
                            content,
                            repo_url,
                            coverage.file,
                            result.definitions,
                            client_bases,
                            csharp_usings,
                        )
                        if b"interface" in content
                        else []
                    ),
                    [],
                )
            elif coverage.language == "php":
                found = extract_php(
                    tree,
                    content,
                    repo_url,
                    coverage.file,
                    result.definitions,
                    laravel=_composer_framework(root, coverage.file, composer)[0]
                    == "laravel",
                    scoped=_symfony_scoped_clients(
                        root,
                        _composer_framework(root, coverage.file, composer)[1],
                        symfony_clients,
                    ),
                    wrapper_calls=php_wrappers.get(coverage.file),
                )
                framework, project = _composer_framework(root, coverage.file, composer)
                if framework is not None:
                    for prefix, namespace in laravel_prefixes.get(
                        coverage.file, [("", "")]
                    ):
                        found_routes, found_unread = extract_laravel(
                            tree,
                            content,
                            repo_url,
                            coverage.file,
                            result.definitions,
                            framework=framework,
                            project=project,
                            prefix=prefix,
                            namespace=namespace,
                        )
                        found[0].extend(found_routes)
                        found[2].extend(found_unread)
            elif coverage.language == "java":
                service, context_path = config.service(coverage.file)
                found = extract_spring(
                    tree,
                    content,
                    repo_url,
                    coverage.file,
                    result.definitions,
                    service=service,
                    context_path=context_path,
                    constants=constants,
                    generated=generated,
                    clients=generated_clients,
                    client_base_fixed=_module_root(root, coverage.file) not in base_set,
                    constructions=constructions,
                )
            else:
                with environment_scope(coverage.file, coverage.language, tree, content):
                    found = extract_web(
                        tree,
                        content,
                        repo_url,
                        coverage.file,
                        result.definitions,
                        coverage.language,
                        package=packages.get(coverage.file.rpartition("/")[0]),
                        nest=nest.get(_node_package(root, coverage.file)),
                        mounts=python_mounts.get(coverage.file),
                        mount_middleware=mount_middleware.get(coverage.file),
                        parameter_routers=python_parameters.get(coverage.file),
                        python_router_of=python_router_of,
                        typed_routers=typed_routers.get(coverage.file),
                        script_route_of=_with_access_paths(
                            script_route_of, library_calls
                        ),
                        script_router_value=(
                            _script_router_framework(indexed, coverage.file)
                            if coverage.language in ("javascript", "typescript")
                            else None
                        ),
                        script_mount=(
                            _script_mount_method(indexed, coverage.file)
                            if coverage.language in ("javascript", "typescript")
                            else None
                        ),
                        fastify_route_of=fastify.route_of,
                        ts_rest_routes=ts_rest.routes,
                        route_object=ts_rest.route_object,
                        client_of=client_of,
                        script_base_of=(
                            calls.base_of
                            if calls is not None
                            and coverage.language in ("javascript", "typescript")
                            else None
                        ),
                        go_routes=go_routes.get(coverage.file, {}),
                        go_mux_handlers=mux_handlers.get(coverage.file, {}),
                        externals=(
                            scripts.externals(coverage.file)
                            if scripts is not None
                            else None
                        ),
                        calls_of=(
                            functools.partial(
                                indexed_calls[coverage.language].calls, coverage.file
                            )
                            if coverage.language in indexed_calls
                            else script_calls_of(coverage.file)
                            if coverage.language in ("javascript", "typescript")
                            else None
                        ),
                        axios_imported=(
                            axios_imported(coverage.file)
                            if coverage.language in ("javascript", "typescript")
                            else None
                        ),
                        spec_operations=spec_operations(),
                    )
            if file_routes or file_unread:
                found = (
                    file_routes + list(found[0]),
                    found[1],
                    file_unread + list(found[2]),
                )
            if coverage.file in tests:
                requests.extend(
                    dataclasses.replace(r, test_source=True) for r in found[1]
                )
                continue
            for languages, read_project in project_readers:
                if coverage.language in languages:
                    read, not_read = read_project(
                        tree, content, repo_url, coverage.file, result.definitions
                    )
                    found[0].extend(read)
                    found[2].extend(not_read)
            if trpc is not None and trpc.covers(coverage.file):
                found[1].extend(
                    trpc_contracts.trpc_requests(
                        trpc, repo_url, coverage.file, result.definitions
                    )
                )
            routes.extend(found[0])
            requests.extend(found[1])
            unread.extend(found[2])
            if coverage.language in (
                "go",
                "java",
                "python",
                "javascript",
                "typescript",
            ):
                with environment_scope(coverage.file, coverage.language, tree, content):
                    found = extract_messaging(
                        tree,
                        content,
                        repo_url,
                        coverage.file,
                        result.definitions,
                        coverage.language,
                        constants=constants,
                        template_exchange=(
                            template_exchange(coverage.file)
                            if coverage.language == "java"
                            else None
                        ),
                        application_prefixes=(
                            application_prefixes(coverage.file)
                            if coverage.language == "java"
                            else None
                        ),
                        calls_of=(
                            functools.partial(
                                _go_calls_of,
                                indexed_calls["go"],
                                coverage.file,
                                function_files,
                            )
                            if coverage.language == "go"
                            else functools.partial(
                                indexed_calls["python"].calls, coverage.file
                            )
                            if coverage.language == "python"
                            and "python" in indexed_calls
                            else functools.partial(calls.calls, coverage.file)
                            if calls is not None and coverage.file in scripts.sources
                            else None
                        ),
                        symbols_at=(
                            functools.partial(_symbols_at, indexed, coverage.file)
                            if coverage.language
                            in ("python", "javascript", "typescript")
                            else None
                        ),
                        definition_values=(
                            functools.partial(_definition_values, indexed, scripts)
                            if coverage.language in ("javascript", "typescript")
                            else None
                        ),
                        go_facts=go_messaging.get(coverage.file),
                        environment=environment_of(coverage.file),
                        config=FileConfig(config_documents, coverage.file, config_used),
                        library_calls=library_calls.get(coverage.file),
                    )
                endpoints.extend(found[0])
                messaging_unread.extend(found[1])
            if coverage.language in ("javascript", "typescript") and (
                b"bull" in content
                or (indexed_queues is not None and b".add" in content)
            ):
                found = script_jobs.endpoints(
                    tree,
                    content,
                    repo_url,
                    coverage.file,
                    result.definitions,
                    coverage.language,
                    scripts.externals(coverage.file)
                    if scripts is not None and coverage.file in scripts.sources
                    else None,
                    calls_of=script_calls_of(coverage.file),
                    queues=indexed_queues,
                )
                endpoints.extend(found[0])
                messaging_unread.extend(found[1])
            if (
                coverage.language in ("javascript", "typescript")
                and coverage.file not in tests
                and indexed is not None
            ):
                found = script_queues.endpoints(
                    coverage.file,
                    tree,
                    content,
                    indexed,
                    repo_url,
                    result.definitions,
                    coverage.language,
                    scripts.externals(coverage.file)
                    if scripts is not None and coverage.file in scripts.sources
                    else None,
                    calls_of=script_calls_of(coverage.file),
                    origins=indexed_queues.origins,
                )
                endpoints.extend(found[0])
                messaging_unread.extend(found[1])
            if (
                coverage.language in ("javascript", "typescript")
                and b"taskQueue" in content
                and coverage.file not in tests
            ):
                found = temporal_queues.endpoints(
                    coverage.file,
                    tree,
                    content,
                    indexed,
                    repo_url,
                    result.definitions,
                    coverage.language,
                    scripts.externals(coverage.file)
                    if scripts is not None and coverage.file in scripts.sources
                    else None,
                )
                endpoints.extend(found[0])
                messaging_unread.extend(found[1])
            if coverage.language in ("javascript", "typescript"):
                package = _node_package(root, coverage.file)
                if package not in datastore_packages:
                    datastore_packages[package] = bool(
                        _package_dependencies(root, package)
                        & datastores.SCRIPT_PACKAGES
                    )
                if datastore_packages[package]:
                    datastore_candidates.extend(
                        datastores.script_candidates(tree, content, coverage.file)
                    )
                    if coverage.file not in tests:
                        datastore_declared.extend(
                            datastores.script_declared_uses(
                                tree, content, coverage.file
                            )
                        )
                    if coverage.file not in tests and b"edis" in content:
                        datastore_constructions.extend(
                            datastores.script_constructions(
                                tree, content, coverage.file
                            )
                        )
            if coverage.language == "python" and (
                b"redis" in content.lower() or b"valkey" in content.lower()
            ):
                python_datastore_candidates.extend(
                    datastores.python_candidates(tree, content, coverage.file)
                )
                if coverage.file not in tests:
                    python_datastore_constructions.extend(
                        datastores.python_constructions(tree, content, coverage.file)
                    )
            if (
                coverage.language in ("javascript", "typescript")
                and coverage.file not in tests
                and (
                    b"publish" in content
                    or b"subscribe" in content
                    or b"request" in content
                    or any(
                        word in content.lower()
                        for word in (b"push", b"pop", b"xadd", b"xread", b"xack")
                        + (b"xgroup", b"xclaim", b"xautoclaim")
                    )
                )
            ):
                package = _node_package(root, coverage.file)
                if package not in redis_packages:
                    redis_packages[package] = bool(
                        _package_dependencies(root, package)
                        & (REDIS_PACKAGES | nats_subjects.SCRIPT_PACKAGES)
                    )
                if redis_packages[package] or any(
                    kind == "redis"
                    for _, kind in library_calls.get(coverage.file, {}).values()
                ):
                    redis_candidates.extend(
                        redis_pubsub.candidates(
                            tree, content, repo_url, coverage.file, result.definitions
                        )
                    )
            if (
                coverage.language in ("javascript", "typescript")
                and coverage.file not in tests
                and (b".code" in content or b"Error(" in content)
            ):
                error_code_sites.extend(error_codes.sites(tree, content, coverage.file))
            if coverage.language == "typescript" and b"@nestjs/graphql" in content:
                found = extract_nest_resolvers(
                    tree,
                    content,
                    repo_url,
                    coverage.file,
                    result.definitions,
                    coverage.language,
                )
                graphql_resolvers.extend(found[0])
                unread.extend(found[1])
            if coverage.language in ("javascript", "typescript") and any(
                needle in content for needle in (b"Query", b"Mutation", b"Subscription")
            ):
                package = _node_package(root, coverage.file)
                if package not in resolver_map_packages:
                    resolver_map_packages[package] = bool(
                        _package_dependencies(root, package) & RESOLVER_MAP_SERVERS
                    )
                if resolver_map_packages[package]:
                    found = extract_resolver_maps(
                        tree,
                        content,
                        repo_url,
                        coverage.file,
                        result.definitions,
                        coverage.language,
                    )
                    graphql_resolvers.extend(found[0])
                    unread.extend(found[1])
                    resolver_references.extend(found[2])
                    found = template_schemas(tree, content, coverage.file)
                    graphql_declared.extend(found[0])
                    unread.extend(found[1])
            if coverage.language in ("javascript", "typescript") and any(
                needle in content for needle in (b"gql", b"graphql", b"GraphQL")
            ):
                package = _node_package(root, coverage.file)
                if package not in client_packages:
                    client_packages[package] = bool(
                        _package_dependencies(root, package) & GRAPHQL_CLIENTS
                    )
                if client_packages[package]:
                    found = client_operations(
                        tree,
                        content,
                        repo_url,
                        coverage.file,
                        result.definitions,
                        coverage.language,
                    )
                    graphql_requests.extend(found[0])
                    unread.extend(found[1])
            if coverage.language == "java" and (
                b"cloud.stream" in content
                or (b"java.util.function" in content and b"@Bean" in content)
            ):
                found = extract_stream(
                    tree, content, coverage.file, result.definitions, constants
                )
                stream_sites.extend(found[0])
                messaging_unread.extend(found[1])
        if trpc is not None:
            routes.extend(
                trpc_contracts.trpc_routes(trpc, repo_url, result.definitions)
            )
        # Routes that framework plugins read through the SCIP index, and
        # those of installed packages the repository mounts.
        installed = InstalledPackages(getattr(self, "_packages_directory", None))
        for languages, read in indexed_route_readers():
            found, not_read = read(
                [source for source in sources if source[0].language in languages],
                indexed,
                result.definitions,
                repo_url,
                router_of=python_router_of,
                packages=installed,
            )
            routes.extend(found)
            unread.extend(not_read)
        unread.extend(
            Unread(file, line, "route", reason)
            for file, line, reason in sorted(set(fastify.unread))
        )

        for path in sorted(
            p for suffix in ("*.graphql", "*.gql") for p in root.rglob(suffix)
        ):
            relative = path.relative_to(root)
            if any(
                part.startswith(".") or part in ("node_modules", "vendor")
                for part in relative.parts
            ):
                continue
            raw = path.read_bytes()
            source = raw.decode("utf-8", errors="replace")
            graphql_documents[relative.as_posix()] = sha256(raw).hexdigest()
            found = schema_fields(source, relative.as_posix())
            graphql_declared.extend(found[0])
            unread.extend(found[1])
            package = _node_package(root, relative.as_posix())
            if package not in client_packages:
                client_packages[package] = bool(
                    _package_dependencies(root, package) & GRAPHQL_CLIENTS
                )
            if client_packages[package]:
                found = operation_fields(source, relative.as_posix())
                graphql_requests.extend(found[0])
                unread.extend(found[1])
        # A script the grammar could not fully parse is not read; in a package
        # with resolver maps it may hold some, so its fields are unknown.
        for file in partial_scripts:
            package = _node_package(root, file)
            if package not in resolver_map_packages:
                resolver_map_packages[package] = bool(
                    _package_dependencies(root, package) & RESOLVER_MAP_SERVERS
                )
            try:
                content = (root / file).read_bytes()
            except OSError:
                continue
            if resolver_map_packages[package] and any(
                key in content for key in (b"Query", b"Mutation", b"Subscription")
            ):
                unread.append(Unread(file, 1, "graphql", "source_not_parsed"))
        found = _follow_resolver_maps(
            root, sources, resolver_references, repo_url, result.definitions
        )
        graphql_resolvers.extend(found[0])
        unread.extend(found[1])
        found = PythonGraphql(
            {
                c.file: (tree, content)
                for c, content, tree in sources
                if c.language == "python"
            },
            indexed,
            repo_url,
            result.definitions,
        ).read()
        graphql_resolvers.extend(found[0])
        graphql_declared.extend(found[1])
        unread.extend(found[2])
        found = _stream_endpoints(root, config, stream_sites, repo_url)
        endpoints.extend(found[0])
        messaging_unread.extend(found[1])
        if datastore_candidates:
            datastore_uses.extend(datastores.script_uses(datastore_candidates, indexed))
            datastore_candidates = []
        if python_datastore_candidates:
            datastore_uses.extend(
                datastores.python_uses(python_datastore_candidates, indexed)
            )
            python_datastore_candidates = []
        if python_datastore_constructions:
            python_reads = defaultdict(list)
            for read in environment_found:
                if read.file in python_modules.sources:
                    python_reads[read.file].append(read)
            datastore_addresses.extend(
                datastores.python_addresses(
                    python_datastore_constructions,
                    indexed,
                    python_reads,
                    python_modules.sources,
                )
            )
            python_datastore_constructions = []
        if datastore_constructions:
            datastore_addresses.extend(
                datastores.script_addresses(datastore_constructions, indexed)
            )
            datastore_constructions = []
        # NATS subjects of Python code (scip-python).
        for c, content, tree in sources:
            if c.language == "python" and c.file not in tests and b"nats" in content:
                found = nats_subjects.python_endpoints(
                    c.file, tree, content, indexed.symbols, repo_url, result.definitions
                )
                endpoints.extend(found[0])
                messaging_unread.extend(found[1])
        # Redis lists and streams used as queues by Python code (scip-python).
        for c, content, tree in sources:
            if (
                c.language == "python"
                and c.file not in tests
                and any(
                    word in content.lower()
                    for word in (b"push", b"pop", b"xadd", b"xread", b"xack", b"xgroup")
                )
            ):
                with environment_scope(c.file, c.language, tree, content):
                    found = redis_lists.python_endpoints(
                        c.file,
                        tree,
                        content,
                        indexed.symbols,
                        repo_url,
                        result.definitions,
                    )
                endpoints.extend(found[0])
                messaging_unread.extend(found[1])
        # Amazon SQS queues and SNS topics: SDK requests in code, and the
        # Lambda functions deployment templates subscribe to them.
        aws_sites = []
        for c, content, tree in sources:
            if c.file in tests or not any(
                m in content for m in aws_messaging.CODE_MARKERS
            ):
                continue
            if c.language == "python":
                aws_sites.extend(aws_messaging.python_sites(c.file, tree, content))
            elif c.language in ("javascript", "typescript"):
                aws_sites.extend(
                    aws_messaging.script_sites(c.file, tree, content, c.language)
                )
            if c.language in ("python", "javascript", "typescript") and any(
                m in content for m in (b"put_events", b"PutEventsCommand", b"putEvents")
            ):
                aws_sites.extend(
                    aws_messaging.event_entries(c.file, tree, content, c.language)
                )
        for file, facts in sorted(go_messaging.items()):
            if file not in tests:
                aws_sites.extend(aws_messaging.go_sites(file, facts[1]))
        aws_templates = [
            t
            for t in (
                aws_messaging.read_template(root, f)
                for f in aws_messaging.template_files(root)
                if f not in tests
            )
            if t is not None
        ]
        source_files = [c.file for c, _, _ in sources]
        for file, tree, content, language in aws_cdk.stack_sources(sources):
            if file in tests:
                continue
            stack = aws_cdk.read_stack(
                root, file, tree, content, language, source_files
            )
            if stack is not None:
                aws_templates.append(stack)
        if aws_sites or aws_templates:
            found = aws_messaging.endpoints(
                root,
                aws_sites,
                aws_templates,
                [c.file for c, _, _ in sources],
                {
                    c.file: (tree, content)
                    for c, content, tree in sources
                    if c.language == "go" and b"aws-lambda-go" in content
                },
                result.definitions,
                repo_url,
            )
            endpoints.extend(found[0])
            messaging_unread.extend(found[1])
        # Background jobs of Python task queues (scip-python): every file's
        # job declarations first, then each file's enqueue calls.
        # Every file of a repository using a task queue library: a job is
        # often declared on a queue object another module builds, in a file
        # that never names the library (the index resolves the decorator).
        job_sources = [
            (c, content, tree)
            for c, content, tree in sources
            if c.language == "python" and c.file not in tests
        ]
        if not any(
            library.replace("-", "_").encode() in content
            for _, content, _ in job_sources
            for library in python_jobs.JOB_METHODS
        ):
            job_sources = []
        jobs = {}
        beat = set(python_jobs.BEAT_SETTINGS)
        dotted, imported = set(), {}
        from ..scip.indexers import python_source_roots

        job_roots = python_source_roots(Path(root)) if job_sources else ()
        for c, content, tree in job_sources:
            # Within the file's scope: a job named by a constant another
            # module defines (name=settings.TASK_NAME) folds to its text.
            with environment_scope(c.file, c.language, tree, content):
                jobs.update(
                    python_jobs.declared_jobs(c.file, tree, content, indexed, job_roots)
                )
            beat |= python_jobs.beat_settings(c.file, tree, content, indexed)
            dotted |= python_jobs.dotted_names(c.file, tree, content, indexed)
            imported.update(
                python_jobs.imported_functions(
                    c.file, tree, content, indexed, job_roots
                )
            )
        # A job enqueued by its dotted name is the function of that path.
        scip_definitions = (
            d for index, _ in scip_indexes if dotted for d in index.definitions
        )
        for symbol, job in python_jobs.dotted_jobs(
            scip_definitions, dotted, imported
        ).items():
            jobs.setdefault(symbol, job)
        if jobs or job_sources:
            for c, content, tree in sources:
                if c.language != "python" or c.file in tests:
                    continue
                with environment_scope(c.file, c.language, tree, content):
                    found = python_jobs.endpoints(
                        c.file,
                        tree,
                        content,
                        indexed,
                        jobs,
                        repo_url,
                        result.definitions,
                        calls_of=functools.partial(
                            indexed_calls["python"].calls, c.file
                        ),
                        beat=beat,
                        arguments_of=functools.partial(
                            indexed_calls["python"].argument_nodes, c.file
                        ),
                    )
                endpoints.extend(found[0])
                messaging_unread.extend(found[1])
        # MQTT topics of Python, JavaScript and TypeScript clients (their
        # SCIP index; Go's are read with the other Go brokers).
        if indexed is not None:
            for c, content, tree in sources:
                if (
                    c.language not in ("python", "javascript", "typescript")
                    or c.file in tests
                    or not mqtt_topics.may_hold(content)
                ):
                    continue
                if c.language in indexed_calls:
                    mqtt_calls_of = functools.partial(
                        indexed_calls[c.language].calls, c.file
                    )
                else:
                    mqtt_calls_of = script_calls_of(c.file)
                with environment_scope(c.file, c.language, tree, content):
                    found = mqtt_topics.endpoints(
                        c.file,
                        c.language,
                        tree,
                        content,
                        indexed,
                        repo_url,
                        result.definitions,
                        calls_of=mqtt_calls_of,
                    )
                endpoints.extend(found[0])
                messaging_unread.extend(found[1])
        # PostgreSQL LISTEN/NOTIFY: the SQL text code runs, asyncpg
        # listeners, and the statements of the repository's SQL files.
        for c, content, tree in sources:
            if (
                c.language not in ("python", "go", "javascript", "typescript")
                or c.file in tests
                or not pg_notify.may_hold(content)
            ):
                continue
            if c.language in indexed_calls:
                pg_calls_of = functools.partial(indexed_calls[c.language].calls, c.file)
            elif calls is not None and c.file in scripts.sources:
                pg_calls_of = functools.partial(calls.calls, c.file)
            else:
                pg_calls_of = None
            with environment_scope(c.file, c.language, tree, content):
                found = pg_notify.endpoints(
                    c.file,
                    c.language,
                    tree,
                    content,
                    repo_url,
                    result.definitions,
                    indexed=indexed,
                    calls_of=pg_calls_of,
                    sql_client=_imports_sql_client(c.language, content),
                )
            endpoints.extend(found[0])
            messaging_unread.extend(found[1])
        for path in sorted(root.rglob("*.sql")):
            relative = path.relative_to(root)
            if (
                any(
                    part.startswith(".") or part in ("node_modules", "vendor")
                    for part in relative.parts
                )
                or not path.is_file()
            ):
                continue
            raw = path.read_bytes()
            if not pg_notify.may_hold(raw):
                continue
            found = pg_notify.sql_file_endpoints(
                relative.as_posix(),
                raw.decode("utf-8", errors="replace"),
                repo_url,
                result.definitions,
            )
            if found[0]:
                sql_documents[relative.as_posix()] = sha256(raw).hexdigest()
            endpoints.extend(found[0])
            messaging_unread.extend(found[1])
        # Django and blinker signals (scip-python resolves the Signal
        # methods; the signal is the name the receiver is bound to).
        if any(
            b"django.dispatch" in content or b"blinker" in content
            for c, content, _ in sources
            if c.language == "python"
        ):
            for c, content, tree in sources:
                if c.language != "python" or c.file in tests:
                    continue
                found = python_signals.endpoints(
                    c.file, tree, content, indexed, repo_url, result.definitions
                )
                endpoints.extend(found[0])
                messaging_unread.extend(found[1])
        # Socket.IO servers and clients (python-socketio, Flask-SocketIO):
        # every file once any names the library, since the server object is
        # often imported from the module that builds it.
        if any(
            b"socketio" in content
            for c, content, _ in sources
            if c.language == "python"
        ):
            for c, content, tree in sources:
                if c.language != "python" or c.file in tests:
                    continue
                with environment_scope(c.file, c.language, tree, content):
                    found = python_sockets.endpoints(
                        c.file,
                        tree,
                        content,
                        indexed,
                        repo_url,
                        result.definitions,
                        calls_of=functools.partial(
                            indexed_calls["python"].calls, c.file
                        ),
                    )
                endpoints.extend(found[0])
                messaging_unread.extend(found[1])
        # Message endpoints that framework plugins read: each prepares over
        # the project's non-test sources in its languages, then reads each
        # of them in its scope.
        for languages, prepare in message_readers():
            chosen = [
                (c, content, tree)
                for c, content, tree in sources
                if c.language in languages and c.file not in tests
            ]
            read = prepare(root, chosen, indexed, environment_scope)
            if read is None:
                continue
            for c, content, tree in chosen:
                with environment_scope(c.file, c.language, tree, content):
                    found = read(
                        c.file, tree, content, indexed, repo_url, result.definitions
                    )
                endpoints.extend(found[0])
                messaging_unread.extend(found[1])
        # Temporal task queues (scip-python names the task_queue keyword as
        # the parameter of the SDK callable it is given to).
        for c, content, tree in sources:
            if (
                c.language != "python"
                or c.file in tests
                or b"temporalio" not in content
            ):
                continue
            with environment_scope(c.file, c.language, tree, content):
                found = temporal_queues.endpoints(
                    c.file, tree, content, indexed, repo_url, result.definitions
                )
            endpoints.extend(found[0])
            messaging_unread.extend(found[1])
        if redis_candidates:
            found = redis_pubsub.endpoints(
                root,
                redis_candidates,
                indexed,
                {
                    c.file: (tree, content)
                    for c, content, tree in sources
                    if c.language in ("javascript", "typescript")
                },
                {(u.file, u.line, u.column): u.client for u in datastore_declared},
                library=library_calls,
                calls_of=(
                    (lambda file: functools.partial(calls.calls, file))
                    if calls is not None
                    else None
                ),
            )
            endpoints.extend(found[0])
            messaging_unread.extend(found[1])
            redis_candidates = []
        if changed:
            raise ValueError(
                "Files changed during analysis: " + ", ".join(sorted(changed))
            )
        protos = grpc_contracts.proto_files(
            root,
            ("*",) if file_patterns is None else tuple(file_patterns),
            () if skip_patterns is None else tuple(skip_patterns),
        )
        # Without .proto files in the repository, services still come from
        # the generated code of a module it depends on.
        servers_found = _go_servers(root, sources)
        go_servers, go_client_calls, go_wire_calls, go_proto_dependencies = (
            servers_found
        )
        grpc = grpc_contracts.collect(
            root,
            grpc_sources,
            result.definitions,
            repo_url,
            protos,
            tests=frozenset(tests),
            servers=go_servers,
            go_calls=go_client_calls,
            wire_calls=go_wire_calls,
            dependency_descriptors=go_proto_dependencies,
        )
        grpc_messages, grpc_carriers = _go_grpc_carriers(
            root, sources, grpc, result.definitions
        )
        # An rpc's google.api.http option is an HTTP route the gRPC method
        # serves through grpc-gateway or Kratos.
        for binding in grpc.http_bindings:
            path = route_path(binding.path)
            routes.append(
                HttpRoute(
                    id=identifier(
                        repo_url,
                        binding.file,
                        f"{binding.verb} {path} {binding.service}/{binding.method}",
                        "HttpRoute",
                        0,
                    ),
                    file=binding.file,
                    line=binding.line,
                    column=0,
                    handler_id=None,
                    methods=(binding.verb,),
                    path=path,
                    framework="grpc-http-annotation",
                    rpc=f"{binding.service}/{binding.method}",
                )
            )
        # Clients a generator writes from an API spec of the repository
        # (framework plugins): each operation is sent from its generated
        # function, read from the spec instead of the generated code's
        # unknown URLs.
        generated_unread = []
        for generator, languages, clients in client_generators():
            files = {
                c.file: content for c, content, _ in sources if c.language in languages
            }
            operations, not_read = clients.read(root, files) if files else ([], [])
            generated_unread.extend((generator, item) for item in not_read)
            outputs = {item.file for item in operations}
            requests = [
                r
                for r in requests
                if not (r.file in outputs and r.client in clients.replaces)
            ]
            for item in operations:
                enclosing = [
                    d
                    for d in result.definitions
                    if d.file == item.file and d.line <= item.line <= d.end_line
                ]
                requests.append(
                    HttpRequest(
                        id=identifier(
                            repo_url, item.file, item.function, "HttpRequest", 0
                        ),
                        file=item.file,
                        line=item.line,
                        column=0,
                        caller_id=max(enclosing, key=lambda d: d.line).id
                        if enclosing
                        else None,
                        method=item.http_method,
                        url=PLACEHOLDER + item.path,
                        client=clients.client,
                        declared_in=f"{item.spec_file}:{item.spec_line}",
                    )
                )
        gateways, gateway_unread = _gateways(root, config, sources)
        proxied, proxy_unread = ProxyRoutes(
            {
                file: source
                for file, source in script_files.items()
                if not _is_test_source(file)
            },
            indexed,
            (lambda file: scripts.externals(file)) if scripts is not None else None,
            resolve_script,
            fastify,
        ).read()
        gateways, gateway_unread = gateways + proxied, gateway_unread + proxy_unread
        routes = _indexed_handlers(
            routes,
            indexed,
            None if scripts is None else scripts.compiler.assigned,
            result.definitions,
        )
        routes, requests = _deployed(root, deployments, routes, requests)
        # A google.api.http route is served by the Go files that register
        # its service's generated HTTP handlers.
        served = {
            route.id: tuple(
                sorted(
                    grpc.http_servers.get(
                        route.rpc.split("/")[0].rpartition(".")[2], ()
                    )
                )
            )
            for route in routes
            if route.rpc is not None
        }
        # The handler a route names, where it is a declaration of its own:
        # a route anchored to the declaration around its registration (a
        # handler the reader could not resolve) names none.
        spans = {d.id: (d.file, d.line, d.end_line) for d in result.definitions}
        handlers = {}
        for r in routes:
            span = spans.get(r.handler_id)
            if span is not None and not (
                span[0] == r.file and span[1] <= r.line <= span[2]
            ):
                handlers[r.id] = r.handler_id
        requests = _named_route_requests(routes, requests)
        resolutions = contract_rules.resolve_requests(
            routes,
            requests,
            gateways,
            deployments.hosts(),
            _programs(root, sources),
            ports=listeners.merge_ports(
                listeners.program_ports(
                    _listen_sites(sources, scripts, go_listens, environment_scope),
                    _projects(root, sources),
                ),
                # Framework configuration a framework listens from.
                listeners.kratos_ports(root),
            ),
            served=served,
            handlers=handlers,
            # Pages a server serves as static files call that server.
            origins=static_origins(
                static_folders(
                    root,
                    sources,
                    _projects(root, sources),
                    (lambda file: scripts.externals(file))
                    if scripts is not None
                    else None,
                ),
                _programs(root, sources),
            ),
        )
        # A NATS subscription with wildcards receives each subject published
        # in the graph that it matches.
        endpoints = nats_subjects.expand_wildcards(endpoints)
        # So does an MQTT subscription with + or # in its filter.
        endpoints = mqtt_topics.expand_wildcards(endpoints)
        # Redux actions: a store's reducers first, then the action sites.
        if indexed is not None:
            redux_packages = {}
            redux_sources = [
                (c, content, tree)
                for c, content, tree in sources
                if c.language in ("javascript", "typescript")
                and c.file not in tests
                and store_actions.uses_redux(root, c.file, redux_packages)
            ]
            known = set()
            script_files = {c.file for c, _, _ in redux_sources}
            # Where the TypeScript compiler resolves each import (tsconfig
            # paths and baseUrl included); a relative path otherwise.
            redux_module = store_actions.module_resolver(
                result,
                lambda f, m: resolve_script_module(f, m, script_files),
            )
            for c, content, tree in redux_sources:
                if b"Store" in content or b"Reducers" in content:
                    known |= store_actions.reducers(
                        c.file,
                        tree,
                        content,
                        indexed,
                        redux_module,
                    )
            for c, content, tree in redux_sources if known else ():
                if b"type" not in content:
                    continue
                found = store_actions.endpoints(
                    c.file,
                    tree,
                    content,
                    indexed,
                    repo_url,
                    result.definitions,
                    c.language,
                    known,
                )
                endpoints.extend(found[0])
                messaging_unread.extend(found[1])
            # Redux Toolkit's generated action types.
            toolkit = store_actions.Toolkit(redux_module)
            # Every file of the package: one importing createSlice through
            # a module of its own still calls Redux Toolkit's, as SCIP
            # resolves it.
            for c, content, tree in redux_sources:
                toolkit.read_aliases(c.file, tree, content, indexed)
            for c, content, tree in redux_sources:
                toolkit.read(c.file, tree, content, indexed, c.language)
            for c, content, tree in redux_sources if toolkit.finish() else ():
                found = toolkit.endpoints(
                    c.file,
                    tree,
                    content,
                    indexed,
                    repo_url,
                    result.definitions,
                    c.language,
                )
                endpoints.extend(found[0])
                messaging_unread.extend(found[1])
            # Store slices: the reducer writing each, the selectors reading it.
            facts = store_slices.Facts()
            facts.toolkit_aliases = toolkit.aliases
            for c, content, tree in redux_sources:
                facts.read(
                    c.file,
                    tree,
                    content,
                    indexed,
                    redux_module,
                )
            if facts.finish():
                package_dirs = {}
                for c, content, tree in redux_sources:
                    found = store_slices.endpoints(
                        c.file,
                        tree,
                        content,
                        indexed,
                        repo_url,
                        result.definitions,
                        facts,
                        store_slices.package_of(root, c.file, package_dirs),
                    )
                    endpoints.extend(found[0])
                    messaging_unread.extend(found[1])
                endpoints = store_slices.scoped(endpoints, facts)
        endpoints = store_actions.matched(endpoints)
        self.last_facts = (result, routes, requests, unread, resolutions)
        self.last_grpc = grpc
        self.last_messages = (endpoints, messaging_unread)

        definitions = {d.id: d for d in result.definitions}
        languages_by_file = {c.file: c for c in result.coverage}
        files, symbols, nodes, relationships = {}, {}, [], []

        def file_node(path):
            if path not in files and path in graphql_documents:
                # A GraphQL document no language tool reads: the repository
                # contains it.
                qualified = f"{repo_url}::{path}::file"
                files[path] = NodeData(
                    ["File"],
                    {
                        "qualified_name": qualified,
                        "repo_url": repo_url,
                        "path": path,
                        "file_path": path,
                        "name": path,
                        "language": "graphql",
                        "file_sha256": graphql_documents[path],
                    },
                )
                relationships.append(
                    RelationshipData(
                        "CONTAINS",
                        ["Repository"],
                        {
                            "qualified_name": f"{repo_url}::repository",
                            "repo_url": repo_url,
                        },
                        ["File"],
                        {"qualified_name": qualified, "repo_url": repo_url},
                        _evidence(GRAPHQL_DOCUMENT_RULE),
                    )
                )
            if path not in files and path in sql_documents:
                # An SQL file no language tool reads that holds a
                # LISTEN/NOTIFY site: the repository contains it.
                qualified = f"{repo_url}::{path}::file"
                files[path] = NodeData(
                    ["File"],
                    {
                        "qualified_name": qualified,
                        "repo_url": repo_url,
                        "path": path,
                        "file_path": path,
                        "name": path,
                        "language": "sql",
                        "file_sha256": sql_documents[path],
                    },
                )
                relationships.append(
                    RelationshipData(
                        "CONTAINS",
                        ["Repository"],
                        {
                            "qualified_name": f"{repo_url}::repository",
                            "repo_url": repo_url,
                        },
                        ["File"],
                        {"qualified_name": qualified, "repo_url": repo_url},
                        _evidence(SQL_FILE_RULE),
                    )
                )
            if path not in files and path in listed_documents:
                # A file no language tool reads that a suspect site names
                # (a numbered migration): the repository contains it.
                qualified = f"{repo_url}::{path}::file"
                files[path] = NodeData(
                    ["File"],
                    {
                        "qualified_name": qualified,
                        "repo_url": repo_url,
                        "path": path,
                        "file_path": path,
                        "name": path,
                        "file_sha256": listed_documents[path],
                    },
                )
                relationships.append(
                    RelationshipData(
                        "CONTAINS",
                        ["Repository"],
                        {
                            "qualified_name": f"{repo_url}::repository",
                            "repo_url": repo_url,
                        },
                        ["File"],
                        {"qualified_name": qualified, "repo_url": repo_url},
                        _evidence(LISTED_FILE_RULE),
                    )
                )
            if path not in files and grpc.proto_readers.get(path) == "protoc":
                # A .proto file protoc reads: the repository contains it.
                qualified = f"{repo_url}::{path}::file"
                files[path] = NodeData(
                    ["File"],
                    {
                        "qualified_name": qualified,
                        "repo_url": repo_url,
                        "path": path,
                        "file_path": path,
                        "name": path,
                        "language": "protobuf",
                        "file_sha256": grpc.proto_files[path],
                    },
                )
                relationships.append(
                    RelationshipData(
                        "CONTAINS",
                        ["Repository"],
                        {
                            "qualified_name": f"{repo_url}::repository",
                            "repo_url": repo_url,
                        },
                        ["File"],
                        {"qualified_name": qualified, "repo_url": repo_url},
                        _evidence(PROTO_FILE_RULE),
                    )
                )
            if path not in files:
                coverage = languages_by_file[path]
                files[path] = NodeData(
                    ["File"],
                    {
                        "qualified_name": f"{repo_url}::{path}::file",
                        "repo_url": repo_url,
                        "path": path,
                        "file_path": path,
                        "name": path,
                        "language": coverage.language,
                        "coverage_status": coverage.status,
                        "file_sha256": coverage.digest,
                    },
                )
            return ["File"], files[path].properties["qualified_name"]

        definitions_by_file = defaultdict(list)
        for d in result.definitions:
            definitions_by_file[d.file].append(d)

        def argument_sources(argument_from, default):
            """The nodes sending a value a helper is given: the functions or
            methods around the calls (``argument_from``, "file:line") whose
            arguments make it, rather than the helper every sender calls
            (``doFetch(url)``), which would tie each request to all of them,
            each with the line of its call; ``[(default, None)]`` when none
            is found."""
            found = []
            for site in argument_from:
                file, _, line = str(site).rpartition(":")
                if not line.isdigit():
                    continue
                line = int(line)
                enclosing = [
                    d
                    for d in definitions_by_file.get(file, ())
                    if d.line <= line <= (d.end_line or d.line)
                ]
                callable_ = [d for d in enclosing if d.kind in ("Function", "Method")]
                if not (callable_ or enclosing):
                    continue
                inner = max(callable_ or enclosing, key=lambda d: (d.line, d.column))
                node = symbol_node(inner.id)
                if node not in (n for n, _ in found):
                    found.append((node, line))
            return found or [(default, None)]

        def symbol_node(definition_id):
            d = definitions[definition_id]
            name = f"{repo_url}::{d.file}::{d.symbol}::{d.id}"
            if definition_id not in symbols:
                # The declaring file, which no language tool writes for a
                # language outside its parsed set (a Spring controller in
                # Java): without it the symbol has no file to be found by.
                file_node(d.file)
                symbols[definition_id] = NodeData(
                    [d.kind, "Symbol"],
                    {
                        "qualified_name": name,
                        "repo_url": repo_url,
                        "definition_id": d.id,
                        "file_path": d.file,
                        "name": d.symbol,
                        "display_name": d.symbol,
                        "kind": d.kind,
                        "start_line": d.line,
                        "end_line": d.end_line,
                        "column": d.column,
                        "end_column": d.end_column,
                        "coordinate_encoding": d.coordinate_encoding,
                    },
                )
            return [d.kind, "Symbol"], name

        route_names = {}
        # The routers framework plugins contribute bring their own rules.
        route_rules = {
            **ROUTE_RULES,
            **{router.model.name: router.rule for router in go_routers()},
        }
        for route in routes:
            name = f"{repo_url}::{route.file}::http-route::{route.id}"
            route_names[route.id] = name
            nodes.append(
                NodeData(
                    ["HttpRoute", "Contract"],
                    {
                        "qualified_name": name,
                        "repo_url": repo_url,
                        "route_id": route.id,
                        "protocol": "http",
                        "name": f"{' '.join(route.methods)} {route.path}",
                        "display_name": f"{' '.join(route.methods)} {route.path}",
                        "methods": list(route.methods),
                        "path": route.path,
                        "framework": route.framework,
                        "file_path": route.file,
                        "line": route.line,
                        **({"service": route.service} if route.service else {}),
                        **({"base_unknown": True} if route.base_unknown else {}),
                        **(
                            {
                                "plugin_mount": True,
                                "package": route.package,
                                "package_file": route.package_file,
                            }
                            if route.package
                            else {}
                        ),
                        **(
                            {"declared_in": route.declared_in}
                            if route.declared_in
                            else {}
                        ),
                    },
                )
            )
            if route.rpc is not None:
                labels = ["GrpcMethod", "Contract"]
                handler = f"{repo_url}::grpc::{route.rpc}"
            elif route.handler_id is None:
                labels, handler = file_node(route.handler_file or route.file)
            else:
                labels, handler = symbol_node(route.handler_id)
            relationships.append(
                RelationshipData(
                    "HANDLES",
                    labels,
                    {"qualified_name": handler, "repo_url": repo_url},
                    ["HttpRoute", "Contract"],
                    {"qualified_name": name, "repo_url": repo_url},
                    {
                        "route_id": route.id,
                        "line": route.line,
                        "column": route.column,
                        **(
                            {"end_line": route.end_line}
                            if route.end_line and route.end_line > route.line
                            else {}
                        ),
                        **(
                            {"middleware": [symbol_node(m)[1] for m in run_before]}
                            if (
                                run_before := route.middleware
                                or route_middleware.get(
                                    (route.file, route.line, route.column), ()
                                )
                            )
                            else {}
                        ),
                        **_evidence(
                            route_rules[
                                route.framework
                                + ("-indexed" if route.receiver_indexed else "")
                                + (f"-{route.found_by}" if route.found_by else "")
                            ]
                        ),
                    },
                )
            )
        # A route or message destination carries the types its handler
        # writes for the request and the response, as the TypeScript
        # compiler resolves them.
        type_declarations = defaultdict(list)
        member_declarations = defaultdict(list)
        for d in definitions.values():
            type_declarations[(d.file, d.symbol.rsplit(".", 1)[-1])].append(d)
            member_declarations[(d.file, d.symbol)].append(d)
        carried = 0
        carried_edges = set()
        payload_unresolved = 0

        carried_roots = []

        def carry(
            labels,
            name,
            file,
            line,
            direction,
            definition_id,
            rule,
            key=None,
            via=(),
            side=None,
            path=(),
            arguments=None,
        ):
            nonlocal carried
            edge = (name, definition_id, direction, key, side, *path)
            if edge in carried_edges:
                return
            carried_edges.add(edge)
            properties = {
                "direction": direction,
                **({"body_key": key} if key else {}),
                **({"document_path": list(path)} if path else {}),
                **({"via": list(via)} if via else {}),
                **({"side": side} if side else {}),
                "file_path": file,
                "line": line,
                **_evidence(rule),
            }
            carried_roots.append(
                (
                    labels,
                    name,
                    direction,
                    definition_id,
                    key,
                    side,
                    properties,
                    path,
                    arguments,
                )
            )
            target_labels, target = symbol_node(definition_id)
            carried += 1
            relationships.append(
                RelationshipData(
                    "CARRIES",
                    labels,
                    {"qualified_name": name, "repo_url": repo_url},
                    target_labels,
                    {"qualified_name": target, "repo_url": repo_url},
                    properties,
                )
            )

        def declaration(file, type_name, line):
            found = [
                d
                for d in type_declarations.get((file, type_name), ())
                if d.line <= line <= d.end_line
            ]
            return found[0].id if len(found) == 1 else None

        shape_nodes = set()

        def carry_shape(
            labels,
            name,
            file,
            line,
            direction,
            shape,
            rule,
            key,
            path,
            via=(),
            arguments=None,
            side=None,
        ):
            """Carry a literal no written type names (a TypeScript object
            literal's Shape, a Go map literal's MapShape: file, line,
            column, keys (name, line, column, shape, types) and spreads) as
            an InlineType node holding a Field per key, marked with the
            names it sends; what each key's value carries is carried under
            the key, and what the literal spreads beside its keys."""
            nonlocal carried
            qualified = (
                f"{repo_url}::{shape.file}::inline-type::{shape.line}:{shape.column}"
            )
            if qualified not in shape_nodes:
                shape_nodes.add(qualified)
                file_node(shape.file)
                nodes.append(
                    NodeData(
                        ["InlineType", "Symbol"],
                        {
                            "qualified_name": qualified,
                            "repo_url": repo_url,
                            "name": "{...}",
                            "display_name": "{...}",
                            "kind": "InlineType",
                            "file_path": shape.file,
                            "start_line": shape.line,
                            "column": shape.column,
                        },
                    )
                )
                for k in shape.keys:
                    member = f"{qualified}.{k.name}"
                    nodes.append(
                        NodeData(
                            ["Field", "Symbol"],
                            {
                                "qualified_name": member,
                                "repo_url": repo_url,
                                "name": k.name,
                                "display_name": k.name,
                                "kind": "Field",
                                "file_path": shape.file,
                                "start_line": k.line,
                                "column": k.column,
                            },
                        )
                    )
                    relationships.append(
                        RelationshipData(
                            "CONTAINS",
                            ["InlineType", "Symbol"],
                            {"qualified_name": qualified, "repo_url": repo_url},
                            ["Field", "Symbol"],
                            {"qualified_name": member, "repo_url": repo_url},
                            _evidence(INLINE_TYPE_RULE),
                        )
                    )
            edge = (name, qualified, direction, key, side, *path)
            if edge not in carried_edges:
                carried_edges.add(edge)
                carried += 1
                relationships.append(
                    RelationshipData(
                        "CARRIES",
                        labels,
                        {"qualified_name": name, "repo_url": repo_url},
                        ["InlineType", "Symbol"],
                        {"qualified_name": qualified, "repo_url": repo_url},
                        {
                            "direction": direction,
                            **({"body_key": key} if key else {}),
                            **({"document_path": list(path)} if path else {}),
                            **({"via": list(via)} if via else {}),
                            **({"side": side} if side else {}),
                            "file_path": file,
                            "line": line,
                            **_evidence(rule if side else INLINE_TYPE_RULE),
                            **wire_fields.edge_properties(
                                shape.file,
                                [(k.name, k.line, k.name) for k in shape.keys],
                                path,
                                False,
                            ),
                        },
                    )
                )
            for k in shape.keys:
                if k.shape is not None:
                    carry_shape(
                        labels,
                        name,
                        file,
                        line,
                        direction,
                        k.shape,
                        rule,
                        key,
                        (*path, k.name),
                        via,
                        arguments,
                        side,
                    )
                    continue
                for type_file, type_name, type_line, _ in k.types:
                    found = declaration(type_file, type_name, type_line)
                    if found is not None:
                        carry(
                            labels,
                            name,
                            file,
                            line,
                            direction,
                            found,
                            rule,
                            key,
                            via=via,
                            path=(*path, k.name),
                            arguments=arguments,
                        )
            for type_file, type_name, type_line, _ in shape.spreads:
                found = declaration(type_file, type_name, type_line)
                if found is not None:
                    carry(
                        labels,
                        name,
                        file,
                        line,
                        direction,
                        found,
                        rule,
                        key,
                        via=via,
                        path=path,
                        arguments=arguments,
                    )

        def carries(file, payloads, labels, name, line, rules):
            nonlocal payload_unresolved
            types = {} if scripts is None else scripts.compiler.types.get(file, {})
            missing = (
                {}
                if scripts is None
                else scripts.compiler.unresolved_types.get(file, {})
            )
            shapes = {} if scripts is None else scripts.compiler.shapes.get(file, {})
            for direction, start, end, key in payloads:
                payload_unresolved += missing.get((start, end), 0)
                shape = shapes.get((start, end))
                if shape is not None:
                    carry_shape(
                        labels,
                        name,
                        file,
                        line,
                        direction,
                        shape,
                        rules[direction],
                        key,
                        (),
                    )
                for type_file, type_name, type_line, _ in types.get((start, end), ()):
                    found = declaration(type_file, type_name, type_line)
                    if found is not None:
                        carry(
                            labels,
                            name,
                            file,
                            line,
                            direction,
                            found,
                            rules[direction],
                            key,
                        )

        trees = {c.file: (tree, content) for c, content, tree in sources}

        def go_helpers(file, function, parameters, bound=None, depth=0, seen=None):
            """[(function node, content, calls, via, bound)] of the module's
            functions a Go handler passes its request context to: the
            type checker's "pass" facts of calls in ``function`` (of
            ``file``) whose argument is one of ``parameters`` (references of
            its parameters that hold the context), followed up to
            _GO_HELPER_DEPTH calls deep; via names the functions
            ("file::symbol"), outermost first. bound maps a helper's
            interface parameters (v any) to the (named type, declaration)
            of the argument the call gives them, through the helpers
            before it."""
            bound = {} if bound is None else bound
            seen = set() if seen is None else seen
            if depth >= _GO_HELPER_DEPTH:
                return []
            start = (function.start_point.row + 1, function.start_point.column)
            end = (function.end_point.row + 1, function.end_point.column)
            found = []
            for item in go_passes.get(file, ()):
                if not start <= (item.line, item.column) < end:
                    continue
                received = {
                    parameter
                    for argument, parameter in item.arguments
                    if argument in parameters and parameter is not None
                }
                callee = item.callee
                if callee is None:
                    continue
                # A call behind a type assertion the caller's value cannot
                # pass ("if p, ok := v.(*Problem); ok" when v holds an
                # EnvResponse) does not run for this caller.
                if any(
                    asserted is not None
                    and value in bound
                    and bound[value][0] is not None
                    and bound[value][0] != asserted
                    for value, asserted in item.guards
                ):
                    continue
                given = {}
                for argument, parameter, sent, where, interface in item.typed:
                    if parameter is None:
                        continue
                    if interface:
                        if argument in bound:
                            given[parameter] = bound[argument]
                    elif sent is not None:
                        given[parameter] = (sent, where)
                # Followed for the context it is given, or for a value of a
                # known type it is handed.
                if not received and not given:
                    continue
                ids = go_declarations.get(callee[1:3], [])
                key = (tuple(ids), tuple(sorted(given.items(), key=repr)))
                if len(ids) != 1 or key in seen:
                    continue
                seen.add(key)
                helper = definitions.get(ids[0])
                calls = go_handler_calls.get(callee[1])
                tree, content = trees.get(callee[1], (None, None))
                if helper is None or tree is None:
                    continue
                node = _declaration_node(tree, helper)
                if node is None:
                    continue
                inside = [
                    c for c in calls or () if helper.line <= c.line <= helper.end_line
                ]
                name = f"{helper.file}::{helper.symbol}"
                found.append((node, content, inside, (name,), given))
                for deeper, text, deeper_calls, via, deeper_bound in go_helpers(
                    callee[1], node, received, given, depth + 1, seen
                ):
                    found.append(
                        (deeper, text, deeper_calls, (name, *via), deeper_bound)
                    )
            return found

        def go_bodies(handler):
            """The declarations whose bodies run for the route's handler:
            the handler, or for a method of an interface (a controller
            registered through its interface), the methods of the module's
            types that implement it."""
            targets = go_dispatches.get((handler.file, handler.line))
            if not targets:
                return [handler]
            found = []
            for target in targets:
                ids = go_declarations.get(target, [])
                if len(ids) == 1 and (d := definitions.get(ids[0])) is not None:
                    found.append(d)
            return found

        handled = []
        for route in routes:
            handler = (
                None if route.handler_id is None else definitions.get(route.handler_id)
            )
            literal = go_literals.get((route.file, route.line, route.column))
            if handler is not None:
                handled.extend((route, body, None) for body in go_bodies(handler))
            elif literal is not None:
                handled.append((route, None, literal))
        # The route's payloads, carried once every body that runs for it has
        # said what the interface fields of its structs hold.
        route_payloads, route_shapes, route_fills = [], [], {}
        for route, handler, literal in handled:
            if handler is not None:
                file = handler.file
            else:
                file = route.file
            # A handler that only delegates makes no context call of its
            # own: its file may give no calls, and its helpers still count.
            calls = go_handler_calls.get(file) or []
            tree, content = trees.get(file, (None, None))
            if tree is None:
                continue
            if handler is not None:
                function = _declaration_node(tree, handler)
                if function is None:
                    continue
                inside = [
                    c for c in calls if handler.line <= c.line <= handler.end_line
                ]
            else:
                function = _go_func_literal(tree, literal[2], literal[3])
                if function is None:
                    continue
                start = (function.start_point.row + 1, function.start_point.column)
                end = (function.end_point.row + 1, function.end_point.column)
                inside = [c for c in calls if start <= (c.line, c.column) < end]
            bodies = [(function, content, inside, (), {})]
            bodies += go_helpers(file, function, _go_parameter_refs(function, file))
            fields = route_fills.setdefault(route.id, {})
            for body, body_content, body_calls, via, bound in bodies:
                # What an interface field of a struct the body builds holds:
                # the value its caller gave the parameter set there.
                start = (body.start_point.row + 1, body.start_point.column)
                end = (body.end_point.row + 1, body.end_point.column)
                # A helper's file leads its name ("file::symbol").
                in_file = via[-1].split("::", 1)[0] if via else file
                for line, column, filled in go_fills.get(in_file, ()):
                    if not start <= (line, column) < end:
                        continue
                    for field_ref, parameter, typed, declared in filled:
                        if parameter is None:
                            sent, where = typed, declared
                        else:
                            sent, where = bound.get(parameter, (None, None))
                        if sent is None or where is None or field_ref is None:
                            continue
                        found = declaration(where[0], sent[1], where[1])
                        if found is not None:
                            held = fields.setdefault(("field", *field_ref[1:3]), [])
                            if found not in held:
                                held.append(found)
                for direction, sent, where, path in handler_payloads(
                    body, body_content, body_calls, bound
                ):
                    if isinstance(sent, MapShape):
                        payload_unresolved += sent.unknown
                        route_shapes.append((route, direction, sent, via))
                        continue
                    if sent is None:
                        payload_unresolved += 1  # an interface value
                        continue
                    type_name = sent[1]
                    if where is None:
                        continue  # a type of a library, outside the module tree
                    found = declaration(where[0], type_name, where[1])
                    if found is None:
                        payload_unresolved += 1
                        continue
                    route_payloads.append((route, direction, found, via, path))
        for route, direction, found, via, path in route_payloads:
            carry(
                ["HttpRoute", "Contract"],
                f"{repo_url}::{route.file}::http-route::{route.id}",
                route.file,
                route.line,
                direction,
                found,
                (GO_HELPER_PAYLOAD_RULES if via else GO_PAYLOAD_RULES)[direction],
                via=list(via),
                path=path,
                arguments=route_fills.get(route.id) or None,
            )
        for route, direction, shape, via in route_shapes:
            carry_shape(
                ["HttpRoute", "Contract"],
                f"{repo_url}::{route.file}::http-route::{route.id}",
                route.file,
                route.line,
                direction,
                shape,
                (GO_HELPER_PAYLOAD_RULES if via else GO_PAYLOAD_RULES)[direction],
                None,
                (),
                via,
                route_fills.get(route.id) or None,
            )

        payload_readers = route_payload_readers()
        python_routes = [r for r in routes if r.framework in payload_readers]
        if python_routes:
            references = ScipReferences(result, scip_indexes, root)
            python_trees = {
                c.file: (content, tree)
                for c, content, tree in sources
                if c.language == "python"
            }
            for route in python_routes:
                reader = payload_readers[route.framework]
                found, unresolved = reader.read(
                    references, python_trees, route, definitions
                )
                payload_unresolved += unresolved
                grouped = defaultdict(list)
                for direction, definition, key, of, path in found:
                    grouped[(direction, key, path or ())].append((definition.id, of))
                for (direction, key, path), entries in grouped.items():
                    ids, arguments = _placed_arguments(entries)
                    for found_id in ids:
                        carry(
                            ["HttpRoute", "Contract"],
                            f"{repo_url}::{route.file}::http-route::{route.id}",
                            route.file,
                            route.line,
                            direction,
                            found_id,
                            reader.rules[direction],
                            key,
                            path=path,
                            arguments=arguments or None,
                        )

        script_handlers = {d.id: d for d in result.definitions}
        for route in routes:
            if route.framework in payload_readers:
                continue
            payload_file, payload_line, payloads = (
                route.file,
                route.line,
                route.payloads,
            )
            if not payloads and route.handler_id in script_handlers:
                # A handler declared elsewhere (an imported controller's
                # function): read in the file declaring it.
                handler = script_handlers[route.handler_id]
                tree, content = trees.get(handler.file, (None, None))
                function = (
                    None
                    if tree is None
                    else declared_function(tree.root_node, handler.line, handler.column)
                )
                if function is not None:
                    payload_file, payload_line = handler.file, handler.line
                    payloads = request_payloads(
                        function, route.framework, content
                    ) + reply_payloads(function, route.framework, content)
            if payloads:
                carries(
                    payload_file,
                    payloads,
                    ["HttpRoute", "Contract"],
                    f"{repo_url}::{route.file}::http-route::{route.id}",
                    payload_line,
                    PAYLOAD_RULES
                    if route.framework == "nestjs"
                    else SCRIPT_REPLY_RULES,
                )
        by_id = {r.id: r for r in requests}
        client_replies_found = _client_reply_types(
            [
                (by_id[r.request_id], route_names[r.route_id])
                for r in resolutions
                if r.status == "linked"
            ],
            trees,
            scripts,
            go_handler_calls,
            lambda: ScipReferences(result, scip_indexes, root),
            declaration,
        )
        replies_of = defaultdict(list)
        for route_name, request, found, rule, of in client_replies_found["links"]:
            replies_of[(route_name, request.id)].append((request, found, rule, of))
        held = (
            (lambda _: None)
            if scripts is None
            else _script_type_parameters_held(scripts.compiler, definitions)
        )
        for (route_name, _), replies in replies_of.items():
            roots, arguments = _placed_arguments(
                _yielded([(f, of) for _, f, _, of in replies], held)
            )
            for request, found, rule, _ in replies:
                if found in roots:
                    carry(
                        ["HttpRoute", "Contract"],
                        route_name,
                        request.file,
                        request.line,
                        "response",
                        found,
                        rule,
                        side="client",
                        arguments=arguments or None,
                    )
        for route_name, request, shape in client_replies_found["shapes"]:
            carry_shape(
                ["HttpRoute", "Contract"],
                route_name,
                request.file,
                request.line,
                "response",
                shape,
                CLIENT_REPLY_RULES["read-shape"],
                None,
                (),
                side="client",
            )
        payload_unresolved += client_replies_found["unresolved"]
        readers = wire_names()
        parsed = {c.file: (c.language, content, tree) for c, content, tree in sources}
        wire_index, caller_trees, mapper_list, type_ids = [], [], [], []
        contents = {file: content for file, (_, content, _) in parsed.items()}

        def resolver(file):
            def resolve(node):
                """(file, tree, content, line, resolve) of each
                declaration of the repository the name ``node`` of
                ``file`` stands for, as the index resolves it."""
                if not wire_index:
                    wire_index.append(ScipReferences(result, scip_indexes, root))
                declared = wire_index[0].declarations(
                    file,
                    node.start_point.row + 1,
                    node.start_point.column,
                    node.text.decode(errors="replace"),
                )
                return [
                    (d.file, parsed[d.file][2], parsed[d.file][1], d.line)
                    + (resolver(d.file),)
                    for d in declared or ()
                    if d.file in parsed
                ]

            return resolve

        def senders(request):
            """(file, start byte, end byte) of each function that sends a
            request another function only describes (it returns the URL in
            an object literal for its callers to send): the callers read
            the reply."""
            source = parsed.get(request.file)
            if source is None or not request.file.endswith(_SCRIPT_SUFFIXES):
                return ()
            _, content, tree = source
            function = _innermost(
                tree, request.line, request.column, _FUNCTION_NODES["script"]
            )
            name = _describing_request(function, tree, request, content)
            if name is None:
                return ()
            if not wire_index:
                wire_index.append(ScipReferences(result, scip_indexes, root))
            if not caller_trees:
                caller_trees.append({f: (t, c) for f, (_, c, t) in parsed.items()})
            return [
                (file, caller.start_byte, caller.end_byte)
                for file, caller in _callers(
                    wire_index[0], caller_trees[0], request.file, name
                )
            ]

        def mappers():
            """The functions of the repository that map a document to a
            type or a type to a document (``WIRE_NAMES`` ``mappers``)."""
            if not mapper_list:
                mapper_list.append(
                    [
                        (file, *m)
                        for file, (language, content, tree) in parsed.items()
                        for languages, names in readers
                        if language in languages and names.mappers is not None
                        for m in names.mappers(tree, content, resolver(file))
                    ]
                )
            return mapper_list[0]

        def declarations(file, line, column, name):
            """(file, line) of each declaration the name written there
            resolves to."""
            if not wire_index:
                wire_index.append(ScipReferences(result, scip_indexes, root))
            declared = wire_index[0].declarations(file, line, column, name)
            return [(d.file, d.line) for d in declared or ()]

        def mapped_bodies(file, start, end):
            """The declaration ids of the types the mappers the function
            spanning ``start``-``end`` of ``file`` names write into a
            document (wire_fields.sent_types)."""
            found = mappers()
            if not found:
                return []
            if not type_ids:
                held = defaultdict(list)
                for d in definitions.values():
                    held[(d.file, d.line)].append(d.id)
                type_ids.append(held)
            span = (file, start, end)
            sent = wire_fields.sent_types(found, [span], contents, declarations)
            return [
                ids[0]
                for place in sent.get(span, ())
                if len(ids := type_ids[0].get(place, ())) == 1
            ]

        for route_name, request, found, rule in _client_body_types(
            [
                (by_id[r.request_id], route_names[r.route_id])
                for r in resolutions
                if r.status == "linked"
            ],
            trees,
            scripts,
            declaration,
            mapped_bodies,
        )["links"]:
            carry(
                ["HttpRoute", "Contract"],
                route_name,
                request.file,
                request.line,
                "request",
                found,
                rule,
                side="client",
            )
        counts = {}
        undisclosed = {}
        for resolution in resolutions:
            key = resolution.status + (
                ":" + resolution.reason if resolution.reason else ""
            )
            counts[key] = counts.get(key, 0) + 1
            request = by_id[resolution.request_id]
            written = (
                (request.method or "?")
                + " "
                + (request.url.replace(PLACEHOLDER, "{?}"))
            )
            if resolution.status != "linked":
                undisclosed.setdefault(request.file, {}).setdefault(
                    resolution.status + "_http_requests", set()
                ).add(written)
                continue
            if request.caller_id is None:
                sender = file_node(request.file)
            else:
                sender = symbol_node(request.caller_id)
            for source, called in argument_sources(request.argument_from, sender):
                relationships.append(
                    RelationshipData(
                        "REQUESTS",
                        source[0],
                        {"qualified_name": source[1], "repo_url": repo_url},
                        ["HttpRoute", "Contract"],
                        {
                            "qualified_name": route_names[resolution.route_id],
                            "repo_url": repo_url,
                        },
                        {
                            "request_id": request.id,
                            "client": request.client,
                            "request": written,
                            # The helper making the call, when the request is
                            # tied to the caller giving it the URL.
                            # Sent by the caller giving a helper the value: the
                            # line of that call, the helper and its own line.
                            **(
                                {
                                    "sent_through": sender[1],
                                    "sent_line": request.line,
                                    "line": called,
                                }
                                if called is not None
                                else {"line": request.line, "column": request.column}
                            ),
                            **(
                                {"url_alternatives": request.alternatives}
                                if request.alternatives > 1
                                else {}
                            ),
                            **(
                                {"argument_from": list(request.argument_from)}
                                if request.argument_from
                                else {}
                            ),
                            **(
                                {"target_service": resolution.target_service}
                                if resolution.target_service
                                else {}
                            ),
                            **(
                                {"gateway": resolution.gateway}
                                if resolution.gateway
                                else {}
                            ),
                            **(
                                {"declared_in": request.declared_in}
                                if request.declared_in
                                else {}
                            ),
                            **(
                                {"host_from": list(request.host_from)}
                                if request.host_from
                                else {}
                            ),
                            **({"test_source": True} if request.test_source else {}),
                            **_environment_evidence(
                                request.environment_from,
                                (
                                    LOCUST_HOST_RULES
                                    if request.host_from
                                    else {
                                        "openapi-java": OPENAPI_REQUEST_RULES,
                                        "openapi-spring-cloud": OPENAPI_FEIGN_REQUEST_RULES,
                                        "oapi-codegen": OAPI_CODEGEN_REQUEST_RULES,
                                        "orval": ORVAL_REQUEST_RULES,
                                        "hey-api": HEY_API_REQUEST_RULES,
                                        "openapi-spec": OPENAPI_SPEC_REQUEST_RULES,
                                    }.get(request.client, REQUEST_RULES)
                                )[resolution.rule_id],
                            ),
                        },
                    )
                )
        graphql_fields = {}
        graphql_project = _projects(root, sources)

        def graphql_scope(file):
            """A server's scope: its Node package, else (a Python server or
            a schema outside any Node package) its project."""
            package = None if file.endswith(".py") else _node_package(root, file)
            return package or graphql_project(file) or "."

        for item in graphql_declared + graphql_resolvers:
            scope = graphql_scope(item.file)
            graphql_fields.setdefault((scope, item.operation, item.field), [[], []])
            index = 0 if isinstance(item, GraphqlDeclaration) else 1
            graphql_fields[(scope, item.operation, item.field)][index].append(item)
        declaring_scopes = {
            scope
            for scope, _, _ in graphql_fields
            if any(graphql_fields[k][0] for k in graphql_fields if k[0] == scope)
        }
        # A package with a resolver map the tool cannot list may resolve any
        # field: its declared fields without a read resolver are unknown.
        opaque_scopes = {
            graphql_scope(u.file)
            for u in unread
            if u.kind == "graphql"
            and u.reason
            in ("resolver_map_not_literal", "resolver_spread", "source_not_parsed")
        }
        graphql_unread = {}
        for (scope, operation, field), (declared, resolving) in sorted(
            graphql_fields.items()
        ):
            full = f"{operation}.{field}"
            name = f"{repo_url}::graphql::{scope}::{full}"
            first = (declared or resolving)[0]
            if not resolving:
                reason = (
                    "resolution_unknown"
                    if scope in opaque_scopes
                    else "declared_not_resolved"
                )
                graphql_unread[reason] = graphql_unread.get(reason, 0) + 1
            elif not declared and scope in declaring_scopes:
                graphql_unread["resolved_not_declared"] = (
                    graphql_unread.get("resolved_not_declared", 0) + 1
                )
            nodes.append(
                NodeData(
                    ["GraphqlField", "Contract"],
                    {
                        "qualified_name": name,
                        "repo_url": repo_url,
                        "protocol": "graphql",
                        "name": full,
                        "display_name": full,
                        "operation": operation,
                        "field": field,
                        "scope": scope,
                        "file_path": first.file,
                        "line": first.line,
                        **(
                            {"declared_in": [f"{d.file}:{d.line}" for d in declared]}
                            if declared
                            else {}
                        ),
                    },
                )
            )
            for field_resolver in resolving:
                if field_resolver.handler_id is None:
                    labels, source = file_node(field_resolver.file)
                else:
                    labels, source = symbol_node(field_resolver.handler_id)
                relationships.append(
                    RelationshipData(
                        "HANDLES",
                        labels,
                        {"qualified_name": source, "repo_url": repo_url},
                        ["GraphqlField", "Contract"],
                        {"qualified_name": name, "repo_url": repo_url},
                        {
                            "line": field_resolver.line,
                            "column": field_resolver.column,
                            **_evidence(
                                GRAPHQL_RESOLVER_RULES[field_resolver.framework]
                            ),
                        },
                    )
                )
        # Each root field a client selects, to a server of the group nearest
        # the client: the server packages whose common directory with the
        # client's package is deepest. In that group, the one server that
        # resolves the field, or else the one that declares it.
        server_scopes = {
            scope
            for (scope, _, _), (_, resolving) in graphql_fields.items()
            if resolving
        } | opaque_scopes
        for coverage, _, _ in sources:
            if coverage.language not in ("javascript", "typescript"):
                continue
            package = _node_package(root, coverage.file)
            if package not in server_packages:
                server_packages[package] = bool(
                    _package_dependencies(root, package) & GRAPHQL_SERVERS
                )
            if server_packages[package]:
                server_scopes.add(package or ".")
        resolving_scopes, declaring_scopes_by_field = {}, {}
        for (scope, operation, field), (declared, resolving) in graphql_fields.items():
            if resolving:
                resolving_scopes.setdefault((operation, field), set()).add(scope)
            elif declared:
                declaring_scopes_by_field.setdefault((operation, field), set()).add(
                    scope
                )

        def nearest(package):
            parts = PurePosixPath(package or ".").parts
            depth = {
                scope: len(
                    list(
                        itertools.takewhile(
                            lambda pair: pair[0] == pair[1],
                            zip(parts, PurePosixPath(scope).parts),
                        )
                    )
                )
                for scope in server_scopes
            }
            deepest = max(depth.values(), default=0)
            return {scope for scope, d in depth.items() if d == deepest}

        groups = {}
        graphql_status = {}  # id(request) -> linked | ambiguous | unresolved
        for request in graphql_requests:
            package = _node_package(root, request.file)
            if package not in groups:
                groups[package] = nearest(package)
            group = groups[package]
            key = (request.operation, request.field)
            scopes = sorted(resolving_scopes.get(key, set()) & group) or sorted(
                declaring_scopes_by_field.get(key, set()) & group
            )
            if len(scopes) != 1:
                reason = "client_field_ambiguous" if scopes else "client_field_unknown"
                graphql_unread[reason] = graphql_unread.get(reason, 0) + 1
                graphql_status[id(request)] = "ambiguous" if scopes else "unresolved"
                continue
            graphql_status[id(request)] = "linked"
            full = f"{request.operation}.{request.field}"
            if request.caller_id is None:
                labels, source = file_node(request.file)
            else:
                labels, source = symbol_node(request.caller_id)
            relationships.append(
                RelationshipData(
                    "REQUESTS",
                    labels,
                    {"qualified_name": source, "repo_url": repo_url},
                    ["GraphqlField", "Contract"],
                    {
                        "qualified_name": f"{repo_url}::graphql::{scopes[0]}::{full}",
                        "repo_url": repo_url,
                    },
                    {
                        "request": full,
                        **({"operation_name": request.name} if request.name else {}),
                        "line": request.line,
                        "column": request.column,
                        **_evidence(GRAPHQL_CLIENT_RULE),
                    },
                )
            )
        grpc_names = {}
        for (service, method), declared in sorted(grpc.index.methods.items()):
            full = f"{service}/{method}"
            name = f"{repo_url}::grpc::{full}"
            grpc_names[(service, method)] = name
            nodes.append(
                NodeData(
                    ["GrpcMethod", "Contract"],
                    {
                        "qualified_name": name,
                        "repo_url": repo_url,
                        "protocol": "grpc",
                        "name": full,
                        "display_name": full,
                        "service": service,
                        "method": method,
                        "file_path": declared[0].file,
                        "line": declared[0].line,
                        "declared_in": [f"{m.file}:{m.line}" for m in declared],
                        # Only when every copy of the proto agrees.
                        **(
                            {"streaming": declared[0].streaming}
                            if len({m.streaming for m in declared}) == 1
                            and declared[0].streaming
                            else {}
                        ),
                        # protoc's request and response message types, when
                        # every copy of the proto agrees.
                        **{
                            key: values.pop()
                            for key, values in (
                                ("request_message", {m.request for m in declared}),
                                ("response_message", {m.response for m in declared}),
                            )
                            if len(values) == 1 and None not in values
                        },
                        # The protobuf message types its Go clients pass
                        # and receive (see CARRIES_MESSAGE).
                        **(
                            {
                                "message_types": sorted(
                                    f"{package}.{name}"
                                    for package, name in grpc_messages[
                                        (service, method)
                                    ]
                                )
                            }
                            if (service, method) in grpc_messages
                            else {}
                        ),
                    },
                )
            )

        def generated_type_members(file, line):
            """[(member, line, wire name, ...)] of the type declared on
            ``line`` of ``file``, as its language plugin reads them."""
            language, content, tree = parsed.get(file, (None, None, None))
            if tree is None:
                return []
            found = wire_fields.members_for(
                readers, language, tree, content, line, True
            )
            return [] if found is None else found[0]

        proto_carried, proto_generated = _proto_type_graph(
            repo_url,
            grpc,
            grpc_names,
            file_node,
            nodes,
            relationships,
            go_proto_files,
            declaration,
            symbol_node,
            python_modules=[
                (c.file, python_descriptors(content.decode("utf-8", "replace")))
                for c, content, _ in sources
                if c.language == "python"
                and (b"AddSerializedFile(" in content or b"serialized_pb=" in content)
            ],
            script_protos=() if scripts is None else scripts.compiler.protos,
            declarations_named=lambda file, name: [
                (d.id, d.line) for d in type_declarations.get((file, name), ())
            ],
            members=lambda file, name: [
                d.id for d in member_declarations.get((file, name), ())
            ],
            type_members=generated_type_members,
        )
        for handler in grpc.handlers:
            labels, source = symbol_node(handler.handler_id)
            relationships.append(
                RelationshipData(
                    "HANDLES",
                    labels,
                    {"qualified_name": source, "repo_url": repo_url},
                    ["GrpcMethod", "Contract"],
                    {
                        "qualified_name": grpc_names[(handler.service, handler.method)],
                        "repo_url": repo_url,
                    },
                    {
                        "line": handler.line,
                        **_evidence(GRPC_SERVER_RULES[handler.rule]),
                    },
                )
            )
        for definition_id, key, carried in grpc_carriers:
            labels, source = symbol_node(definition_id)
            relationships.append(
                RelationshipData(
                    "CARRIES_MESSAGE",
                    labels,
                    {"qualified_name": source, "repo_url": repo_url},
                    ["GrpcMethod", "Contract"],
                    {"qualified_name": grpc_names[key], "repo_url": repo_url},
                    {
                        "message_types": [f"{p}.{n}" for p, n in carried],
                        **_evidence(CARRIES_MESSAGE_RULE),
                    },
                )
            )
        grpc_counts = {}
        grpc_calls = {c.id: c for c in grpc.calls}
        for resolution in grpc.resolutions:
            key = resolution.status + (
                ":" + resolution.reason if resolution.reason else ""
            )
            grpc_counts[key] = grpc_counts.get(key, 0) + 1
            call = grpc_calls[resolution.call_id]
            written = f"{call.service}.{call.method}"
            if resolution.status != "linked":
                undisclosed.setdefault(call.file, {}).setdefault(
                    resolution.status + "_grpc_calls", set()
                ).add(written)
                continue
            if call.caller_id is None:
                source = file_node(call.file)
            else:
                source = symbol_node(call.caller_id)
            relationships.append(
                RelationshipData(
                    "REQUESTS",
                    source[0],
                    {"qualified_name": source[1], "repo_url": repo_url},
                    ["GrpcMethod", "Contract"],
                    {
                        "qualified_name": grpc_names[
                            (resolution.service, resolution.method)
                        ],
                        "repo_url": repo_url,
                    },
                    {
                        "request_id": call.id,
                        "request": written,
                        "line": call.line,
                        "column": call.column,
                        **({"test_source": True} if call.test_source else {}),
                        **_evidence(
                            {
                                GRPC_CONNECT_CALL_RULE.rule_id: GRPC_CONNECT_CALL_RULE,
                                GRPC_NEST_CALL_RULE.rule_id: GRPC_NEST_CALL_RULE,
                                GRPC_GO_TYPED_CALL_RULE.rule_id: (
                                    GRPC_GO_TYPED_CALL_RULE
                                ),
                                GRPC_GO_WIRE_CALL_RULE.rule_id: (
                                    GRPC_GO_WIRE_CALL_RULE
                                ),
                            }.get(call.rule, GRPC_CALL_RULE)
                        ),
                    },
                )
            )
        for path, values in undisclosed.items():
            file_node(path)
            files[path].properties.update(
                {key: sorted(items) for key, items in sorted(values.items())}
            )
        # Environment variables the code reads, from the innermost
        # declaration around the read (else the file).
        enclosing = defaultdict(list)
        for d in result.definitions:
            enclosing[d.file].append(d)
        environment_nodes = {}
        # A library's own reads count for the variables a deployment of
        # the repository sets: a library reads many (its debug and color
        # switches) that nothing here configures.
        library_seen = set()
        deployed_names = {
            name for unit in deployments.units for name, _ in unit.environment
        }
        for read in sorted(
            set(environment_found), key=lambda r: (r.file, r.line, r.column, r.name)
        ):
            if read.file not in languages_by_file:
                continue
            if read.function.startswith("library ") and read.name not in deployed_names:
                continue
            point = (read.line, read.column)
            around = [
                d
                for d in enclosing[read.file]
                if (d.line, d.column) <= point <= (d.end_line, d.end_column)
            ]
            if around:
                inner = max(around, key=lambda d: (d.line, d.column))
                source = symbol_node(inner.id)
            else:
                source = file_node(read.file)
            if read.function.startswith("library "):
                # A library's read once in each function (sorted: its first
                # call there).
                key = (source[1], read.name, read.via.split(" ")[0])
                if key in library_seen:
                    continue
                library_seen.add(key)
            name = environment_name(repo_url, read.name)
            environment_nodes.setdefault(
                name,
                NodeData(
                    ["EnvironmentVariable"],
                    {
                        "qualified_name": name,
                        "repo_url": repo_url,
                        "name": read.name,
                        "display_name": read.name,
                    },
                ),
            )
            relationships.append(
                RelationshipData(
                    "SETS_ENV" if read.sets else "READS_ENV",
                    source[0],
                    {"qualified_name": source[1], "repo_url": repo_url},
                    ["EnvironmentVariable"],
                    {"qualified_name": name, "repo_url": repo_url},
                    {
                        "line": read.line,
                        "column": read.column,
                        "function": read.function,
                        "file_path": read.file,
                        **({"via": read.via} if read.via else {}),
                        **(
                            {"test_source": True}
                            if read.file in environment_tests
                            else {}
                        ),
                        **_evidence(ENV_READ_RULES[read.function]),
                    },
                )
            )
        # Configuration keys the code reads, from the innermost declaration
        # around the read (else the file).
        for file, line, column, path, reader in sorted(set(config_reads)):
            if file not in languages_by_file:
                continue
            point = (line, column)
            around = [
                d
                for d in enclosing[file]
                if (d.line, d.column) <= point <= (d.end_line, d.end_column)
            ]
            if around:
                source = symbol_node(max(around, key=lambda d: (d.line, d.column)).id)
            else:
                source = file_node(file)
            name = config_key_name(repo_url, path)
            environment_nodes.setdefault(
                name,
                NodeData(
                    ["ConfigKey"],
                    {
                        "qualified_name": name,
                        "repo_url": repo_url,
                        "name": path.lower(),
                        "display_name": path.lower(),
                    },
                ),
            )
            relationships.append(
                RelationshipData(
                    "READS_CONFIG",
                    source[0],
                    {"qualified_name": source[1], "repo_url": repo_url},
                    ["ConfigKey"],
                    {"qualified_name": name, "repo_url": repo_url},
                    {
                        "line": line,
                        "column": column,
                        "file_path": file,
                        **({"test_source": True} if file in environment_tests else {}),
                        **_evidence(CONFIG_READ_RULES[reader]),
                    },
                )
            )
        nodes.extend(environment_nodes[k] for k in sorted(environment_nodes))
        # Kubernetes annotation and label keys one program writes on an
        # object and another reads, and the status condition types a
        # controller sets and other code reads, from the type checker.
        metadata_nodes = {}
        written_conditions = {
            m.key for m in go_metadata if m.kind == "condition" and m.writes
        }
        metadata_uses = [
            m
            for m in go_metadata
            if m.kind != "condition" or m.writes or m.key in written_conditions
        ]
        # The constants each key is written as, so a key resolves by them.
        constant_names = defaultdict(set)
        for use in metadata_uses:
            if use.constant:
                constant_names[use.key].add(use.constant.rsplit(".", 1)[-1])
        for use in metadata_uses:
            point = (use.line, use.column)
            around = [
                d
                for d in enclosing[use.file]
                if (d.line, d.column) <= point <= (d.end_line, d.end_column)
            ]
            if around:
                source = symbol_node(max(around, key=lambda d: (d.line, d.column)).id)
            else:
                source = file_node(use.file)
            name = f"{repo_url}::k8s-{use.kind}::{use.key}"
            metadata_nodes.setdefault(
                name,
                NodeData(
                    ["MetadataKey"],
                    {
                        "qualified_name": name,
                        "repo_url": repo_url,
                        "name": use.key,
                        "display_name": use.key,
                        "kind": use.kind,
                        **(
                            {"constants": sorted(constant_names[use.key])}
                            if constant_names.get(use.key)
                            else {}
                        ),
                    },
                ),
            )
            relationships.append(
                RelationshipData(
                    "SETS_METADATA" if use.writes else "READS_METADATA",
                    source[0],
                    {"qualified_name": source[1], "repo_url": repo_url},
                    ["MetadataKey"],
                    {"qualified_name": name, "repo_url": repo_url},
                    {
                        "line": use.line,
                        "column": use.column,
                        "file_path": use.file,
                        "kind": use.kind,
                        **_evidence(
                            CONDITION_RULE if use.kind == "condition" else METADATA_RULE
                        ),
                    },
                )
            )
        nodes.extend(metadata_nodes[k] for k in sorted(metadata_nodes))

        # JSON-RPC methods: Go clients calling one by name, and the methods
        # of interfaces a TypeScript JSON-RPC proxy serves.
        proxied = set()
        for coverage, content, tree in sources:
            if coverage.language == "typescript" and b"Proxy" in content:
                proxied |= jsonrpc_contracts.proxied_interfaces(tree, content)
        lines_of = {}

        def interface_header(definition):
            if definition.file not in lines_of:
                try:
                    lines_of[definition.file] = (
                        (root / definition.file)
                        .read_text(encoding="utf-8", errors="replace")
                        .splitlines()
                    )
                except OSError:
                    lines_of[definition.file] = []
            text = "\n".join(
                lines_of[definition.file][definition.line - 1 : definition.end_line]
            )
            return text.split("{", 1)[0]

        served = jsonrpc_contracts.served_methods(
            proxied,
            [d for d in result.definitions if d.file.endswith((".ts", ".tsx"))],
            interface_header,
        )
        jsonrpc_nodes = {}

        def jsonrpc_node(method):
            name = f"{repo_url}::jsonrpc::{method}"
            jsonrpc_nodes.setdefault(
                name,
                NodeData(
                    ["JsonRpcMethod", "Contract"],
                    {
                        "qualified_name": name,
                        "repo_url": repo_url,
                        "name": method,
                        "display_name": method,
                        "protocol": "jsonrpc",
                    },
                ),
            )
            return name

        # vscode-jsonrpc (and the language server packages on it): the
        # methods scripts send and register handlers for.
        script_types = {}
        script_uses = []
        family = [
            (coverage, content, tree)
            for coverage, content, tree in sources
            if coverage.language in ("javascript", "typescript")
            and any(p.encode() in content for p in jsonrpc_contracts.SCRIPT_PACKAGES)
        ]
        for coverage, content, tree in family:
            script_types[coverage.file] = jsonrpc_contracts.message_types(tree, content)

        def types_of(file, module):
            target = None if scripts is None else scripts.resolve(file, module)
            if target is None:
                return None
            if target not in script_types:
                # A directory linked into the repository: the file it holds.
                try:
                    target = (root / target).resolve().relative_to(root).as_posix()
                except (OSError, ValueError):
                    return None
            return script_types.get(target)

        for coverage, content, tree in family:
            folder = Folder(
                coverage.language,
                tree.root_node,
                content,
                None if scripts is None else scripts.externals(coverage.file),
            )

            def evaluate(node, folder=folder):
                value = folder.evaluate(node)
                return None if not value or PLACEHOLDER in value else value

            script_uses += jsonrpc_contracts.script_uses(
                coverage.file, tree, content, types_of, evaluate
            )

        def enclosing_node(file, line, column):
            around = [
                d
                for d in enclosing[file]
                if (d.line, d.column) <= (line, column) <= (d.end_line, d.end_column)
            ]
            if around:
                return symbol_node(max(around, key=lambda d: (d.line, d.column)).id)
            return file_node(file)

        handled = [
            (file, line, column, name, "go", JSONRPC_GO_HANDLER_RULE)
            for file, line, column, name in go_jsonrpc_handles
        ] + [
            (u.file, u.line, u.column, u.name, u.function, JSONRPC_SCRIPT_RULE)
            for u in script_uses
            if u.handles
        ]
        for file, line, column, name, function, rule in sorted(set(handled)):
            labels, source = enclosing_node(file, line, column)
            relationships.append(
                RelationshipData(
                    "HANDLES",
                    labels,
                    {"qualified_name": source, "repo_url": repo_url},
                    ["JsonRpcMethod", "Contract"],
                    {"qualified_name": jsonrpc_node(name), "repo_url": repo_url},
                    {
                        "line": line,
                        "column": column,
                        "file_path": file,
                        "function": function,
                        **_evidence(rule),
                    },
                )
            )
        served_names = {method for _, method in served} | {
            name for _, _, _, name, _, _ in handled
        }
        for definition, method in served:
            labels, source = symbol_node(definition.id)
            relationships.append(
                RelationshipData(
                    "HANDLES",
                    labels,
                    {"qualified_name": source, "repo_url": repo_url},
                    ["JsonRpcMethod", "Contract"],
                    {"qualified_name": jsonrpc_node(method), "repo_url": repo_url},
                    {"line": definition.line, **_evidence(JSONRPC_PROXY_RULE)},
                )
            )
        jsonrpc_unserved = 0
        jsonrpc_requests = sorted(
            set(go_jsonrpc_requests)
            | {
                jsonrpc_contracts.JsonRpcRequest(
                    u.file, u.line, u.column, u.name, u.function
                )
                for u in script_uses
                if not u.handles
            },
            key=lambda r: (r.file, r.line, r.column, r.name),
        )
        for request in jsonrpc_requests:
            if request.name not in served_names:
                # A method no repository interface serves: another
                # program's, or a server the rules do not read.
                jsonrpc_unserved += 1
                continue
            point = (request.line, request.column)
            around = [
                d
                for d in enclosing[request.file]
                if (d.line, d.column) <= point <= (d.end_line, d.end_column)
            ]
            if around:
                source = symbol_node(max(around, key=lambda d: (d.line, d.column)).id)
            else:
                source = file_node(request.file)
            relationships.append(
                RelationshipData(
                    "REQUESTS",
                    source[0],
                    {"qualified_name": source[1], "repo_url": repo_url},
                    ["JsonRpcMethod", "Contract"],
                    {
                        "qualified_name": jsonrpc_node(request.name),
                        "repo_url": repo_url,
                    },
                    {
                        "request": request.name,
                        "function": request.function,
                        "line": request.line,
                        "column": request.column,
                        "file_path": request.file,
                        **_evidence(
                            JSONRPC_GO_CALL_RULE
                            if request.function.startswith("jsonrpc2.")
                            else JSONRPC_SCRIPT_RULE
                        ),
                    },
                )
            )
        nodes.extend(jsonrpc_nodes[k] for k in sorted(jsonrpc_nodes))
        # Typed error codes: the code that raises one and the code that
        # reacts to it meet at the code's node.
        codes = {}
        resolved_sites = []
        for site in sorted(
            set(error_code_sites), key=lambda e: (e.file, e.line, e.column, e.role)
        ):
            if site.file not in languages_by_file:
                continue
            code = error_codes.resolved_code(site, indexed)
            if code is not None:
                resolved_sites.append((site, code))
        caught = {code for site, code in resolved_sites if site.role == "catch"}
        for site, code in resolved_sites:
            if code not in caught:
                continue
            point = (site.line, site.column)
            around = [
                d
                for d in enclosing[site.file]
                if (d.line, d.column) <= point <= (d.end_line, d.end_column)
            ]
            if around:
                source = symbol_node(max(around, key=lambda d: (d.line, d.column)).id)
            else:
                source = file_node(site.file)
            name = f"{repo_url}::error-code::{code}"
            codes.setdefault(
                name,
                NodeData(
                    ["ErrorCode", "Contract"],
                    {
                        "qualified_name": name,
                        "repo_url": repo_url,
                        "protocol": "error-code",
                        "name": code,
                        "display_name": code,
                    },
                ),
            )
            relationships.append(
                RelationshipData(
                    "RAISES" if site.role == "raise" else "CATCHES",
                    source[0],
                    {"qualified_name": source[1], "repo_url": repo_url},
                    ["ErrorCode", "Contract"],
                    {"qualified_name": name, "repo_url": repo_url},
                    {
                        "line": site.line,
                        "column": site.column,
                        "file_path": site.file,
                        "written": site.code,
                        **_evidence(ERROR_CODE_RULES[site.role]),
                    },
                )
            )
        nodes.extend(codes[k] for k in sorted(codes))
        # Calls on a datastore's client, from the innermost declaration
        # around the call (else the file), to the repository's datastore.
        stores = {}
        used = set()
        # Which server a client talks to. When projects of the repository
        # build clients from different addresses (configuration keys or
        # environment variables), each address is a Datastore of its own, holding the
        # uses in the projects that build their client from it; the uses in
        # a project that builds none (a library handed a client) are on the
        # store's "address unknown" Datastore, ADDRESSED_BY every address.
        # Both are INSTANCE_OF the store's Datastore, the one subject for
        # all of them.
        project_of = _projects(root, sources)
        address_keys, project_keys = defaultdict(set), defaultdict(set)
        datastore_addresses = [
            a
            for a in sorted(set(datastore_addresses), key=repr)
            if a.file in languages_by_file
        ]
        for address in datastore_addresses:
            ident = (
                "EnvironmentVariable"
                if address.source.endswith("env")
                else "ConfigKey",
                address.key,
            )
            address_keys[address.store].add(ident)
            project = project_of(address.file)
            if project is not None:
                project_keys[(address.store, project)].add(ident)

        # Split only where projects build clients from different addresses:
        # one project's several addresses tell no use apart.
        split_stores = {
            store
            for store in address_keys
            if len({frozenset(v) for (st, _), v in project_keys.items() if st == store})
            >= 2
        }

        def datastore_node(store, ident=None):
            """The Datastore of ``store`` at the address ``ident`` (None: the
            store itself; "unknown": its clients of unknown address)."""
            name = f"{repo_url}::datastore::{store}"
            label = store
            if ident == "unknown":
                name, label = f"{name}::unaddressed", f"{store} (address unknown)"
            elif ident is not None:
                name, label = f"{name}::{ident[1]}", f"{store} {ident[1]}"
            if name not in stores:
                stores[name] = NodeData(
                    ["Datastore", "Contract"],
                    {
                        "qualified_name": name,
                        "repo_url": repo_url,
                        "protocol": store,
                        "name": label,
                        "display_name": label,
                        **(
                            {"address": ident[1]}
                            if ident not in (None, "unknown")
                            else {}
                        ),
                    },
                )
                if ident is not None:
                    datastore_node(store)
                    relationships.append(
                        RelationshipData(
                            "INSTANCE_OF",
                            ["Datastore", "Contract"],
                            {"qualified_name": name, "repo_url": repo_url},
                            ["Datastore", "Contract"],
                            {
                                "qualified_name": f"{repo_url}::datastore::{store}",
                                "repo_url": repo_url,
                            },
                            _evidence(DATASTORE_INSTANCE_RULE),
                        )
                    )
            return name

        def instances(store, file):
            """The Datastores a client of ``store`` used in ``file`` is."""
            if store not in split_stores:
                return [datastore_node(store)]
            project = project_of(file)
            keys = project_keys.get((store, project)) if project is not None else None
            if not keys:
                return [datastore_node(store, "unknown")]
            return [datastore_node(store, ident) for ident in sorted(keys)]

        # The index's reading of a call wins over the declared type's.
        indexed_at = {(u.file, u.line, u.column) for u in datastore_uses}
        datastore_uses = [
            *datastore_uses,
            *(
                u
                for u in datastore_declared
                if (u.file, u.line, u.column) not in indexed_at
            ),
        ]
        for use in sorted(
            set(datastore_uses), key=lambda u: (u.file, u.line, u.column, u.method)
        ):
            if use.file not in languages_by_file:
                continue
            point = (use.line, use.column)
            around = [
                d
                for d in enclosing[use.file]
                if (d.line, d.column) <= point <= (d.end_line, d.end_column)
            ]
            if around:
                source = symbol_node(max(around, key=lambda d: (d.line, d.column)).id)
            else:
                source = file_node(use.file)
            for name in instances(use.store, use.file):
                if (source[1], use.file, use.line, name) in used:
                    continue
                used.add((source[1], use.file, use.line, name))
                relationships.append(
                    RelationshipData(
                        "USES_DATASTORE",
                        source[0],
                        {"qualified_name": source[1], "repo_url": repo_url},
                        ["Datastore", "Contract"],
                        {"qualified_name": name, "repo_url": repo_url},
                        {
                            "line": use.line,
                            "column": use.column,
                            "method": use.method,
                            "client": use.client,
                            "file_path": use.file,
                            **_evidence(
                                DATASTORE_DECLARED_RULE
                                if use.declared
                                else DATASTORE_RULES[use.client]
                            ),
                        },
                    )
                )
        # Where a client is built from a configuration key or an
        # environment variable: the deployment's value names the server.
        keys = {}
        address_edges = []
        for address in datastore_addresses:
            if address.source.endswith("env"):
                label = "EnvironmentVariable"
                key = environment_name(repo_url, address.key)
            else:
                label = "ConfigKey"
                key = config_key_name(repo_url, address.key)
            # A variable the code reads has its node written above.
            if key not in environment_nodes:
                keys.setdefault(
                    key,
                    NodeData(
                        [label],
                        {
                            "qualified_name": key,
                            "repo_url": repo_url,
                            "name": address.key,
                            "display_name": address.key,
                        },
                    ),
                )
            split = address.store in split_stores
            address_edges.append(
                (
                    address,
                    datastore_node(
                        address.store, (label, address.key) if split else None
                    ),
                    label,
                    key,
                    split,
                )
            )
        nodes.extend(keys[k] for k in sorted(keys))
        topics = {}
        topics_on = set()
        payload_keys = PayloadKeys(self.repo_path)
        for endpoint in endpoints:
            name = (
                f"{repo_url}::{endpoint.broker}::message-destination::"
                f"{endpoint.destination}"
            )
            topics.setdefault(
                name,
                NodeData(
                    ["MessageDestination", "Contract"],
                    {
                        "qualified_name": name,
                        "repo_url": repo_url,
                        "protocol": endpoint.broker,
                        "name": f"{endpoint.broker} {endpoint.destination}",
                        "display_name": f"{endpoint.broker} {endpoint.destination}",
                        "destination": endpoint.destination,
                    },
                ),
            )
            for store in (
                instances(endpoint.broker, endpoint.file)
                if endpoint.broker in datastores.STORES
                else ()
            ):
                # The channel lives on the datastore its client talks to.
                if (name, store) in topics_on:
                    continue
                topics_on.add((name, store))
                relationships.append(
                    RelationshipData(
                        "ON_DATASTORE",
                        ["MessageDestination", "Contract"],
                        {"qualified_name": name, "repo_url": repo_url},
                        ["Datastore", "Contract"],
                        {"qualified_name": store, "repo_url": repo_url},
                        {
                            "file_path": endpoint.file,
                            "line": endpoint.line,
                            "client": endpoint.client,
                            **_evidence(DATASTORE_CHANNEL_RULE),
                        },
                    )
                )
            payload_unresolved += endpoint.payloads_unread
            if endpoint.payloads:
                carries(
                    endpoint.file,
                    endpoint.payloads,
                    ["MessageDestination", "Contract"],
                    name,
                    endpoint.line,
                    (
                        SENT_PAYLOAD_RULES[endpoint.client]
                        if endpoint.role == "publish"
                        else MESSAGE_PAYLOAD_RULES
                    ),
                )
            for direction, sent in endpoint.types:
                found = None if sent is None else declaration(*sent)
                if found is None:
                    payload_unresolved += 1
                    continue
                carry(
                    ["MessageDestination", "Contract"],
                    name,
                    endpoint.file,
                    endpoint.line,
                    direction,
                    found,
                    SENT_PAYLOAD_RULES[endpoint.client][direction],
                )
            if endpoint.declaration_id is None:
                sender = file_node(endpoint.file)
            else:
                sender = symbol_node(endpoint.declaration_id)
            for source, called in argument_sources(endpoint.argument_from, sender):
                relationships.append(
                    RelationshipData(
                        "PUBLISHES" if endpoint.role == "publish" else "CONSUMES",
                        source[0],
                        {"qualified_name": source[1], "repo_url": repo_url},
                        ["MessageDestination", "Contract"],
                        {"qualified_name": name, "repo_url": repo_url},
                        {
                            "endpoint_id": endpoint.id,
                            "client": endpoint.client,
                            # The keys of the literal the message is built
                            # from, where the publishing call builds one.
                            **(
                                {"payload_keys": keys}
                                if endpoint.role == "publish"
                                and (
                                    keys := payload_keys(
                                        endpoint.file, endpoint.line, endpoint.column
                                    )
                                )
                                else {}
                            ),
                            # Sent by the caller giving a helper the value: the
                            # line of that call, the helper and its own line.
                            **(
                                {
                                    "sent_through": sender[1],
                                    "sent_line": endpoint.line,
                                    "line": called,
                                }
                                if called is not None
                                else {"line": endpoint.line, "column": endpoint.column}
                            ),
                            **(
                                {"service": endpoint.service}
                                if endpoint.service
                                else {}
                            ),
                            **(
                                {"service_module": endpoint.module}
                                if endpoint.module
                                else {}
                            ),
                            **(
                                {
                                    "service_identity_rule": IDENTITY_RULES[
                                        endpoint.service_identity
                                    ].rule_id
                                }
                                if endpoint.service_identity
                                else {}
                            ),
                            **(
                                {"deployed_as": list(endpoint.deployed_as)}
                                if endpoint.deployed_as
                                else {}
                            ),
                            **(
                                {"scope": list(endpoint.scope)}
                                if endpoint.scope
                                else {}
                            ),
                            **(
                                {"value_lines": list(endpoint.value_lines)}
                                if endpoint.value_lines
                                else {}
                            ),
                            **(
                                {
                                    "argument_from": list(endpoint.argument_from),
                                    "site_rule": _endpoint_rule(endpoint).rule_id,
                                    **_evidence(ARGUMENT_RULE),
                                }
                                if endpoint.argument_from
                                else _evidence(_endpoint_rule(endpoint))
                            ),
                            **(
                                {
                                    "config_keys": sorted(
                                        {key for key, _ in endpoint.config}
                                    ),
                                    "config_files": sorted(
                                        {f for _, f in endpoint.config}
                                    ),
                                    "site_rule": _endpoint_rule(endpoint).rule_id,
                                    **_evidence(CONFIG_VALUE_RULE),
                                }
                                if endpoint.config
                                else {}
                            ),
                        },
                    )
                )
        nodes.extend(topics[name] for name in sorted(topics))
        for address, store, label, key, split in address_edges:
            # A client of unknown address may be built from any of them.
            unknown = f"{repo_url}::datastore::{address.store}::unaddressed"
            for name in [store, *([unknown] if split and unknown in stores else [])]:
                relationships.append(
                    RelationshipData(
                        "ADDRESSED_BY",
                        ["Datastore", "Contract"],
                        {"qualified_name": name, "repo_url": repo_url},
                        [label],
                        {"qualified_name": key, "repo_url": repo_url},
                        {
                            "file_path": address.file,
                            "line": address.line,
                            "client": address.client,
                            **(
                                {"default": address.default}
                                if address.default is not None
                                else {}
                            ),
                            **({"possible": True} if name == unknown else {}),
                            **_evidence(DATASTORE_ADDRESS_RULES[address.source]),
                        },
                    )
                )
        nodes.extend(stores[k] for k in sorted(stores))

        def mapped():
            """{(file, line, sending): {member: name}} of the functions
            that map documents to types where a request's function names
            them (wire_fields.mapped_names)."""
            if mapping:
                return mapping[0]
            found = mappers()
            starts = set()
            for resolution in resolutions if found else ():
                if resolution.status != "linked":
                    continue
                request = by_id[resolution.request_id]
                places = [(request.file, request.line)]
                for site in request.argument_from:
                    for call in (*getattr(site, "through", ()), site):
                        file, _, line = call.rpartition(":")
                        if line.isdigit():
                            places.append((file, int(line)))
                for file, line in places:
                    span = _function_around(parsed.get(file), line)
                    if span is not None:
                        starts.add((file, *span))
                starts.update(senders(request))

            mapping.append(
                wire_fields.mapped_names(found, starts, contents, declarations)
            )
            return mapping[0]

        mapping = []
        index_members = []

        def derived(definition):
            """[(member, file, line)] the index names as members of the
            type ``definition`` declares (``Type#member.``)."""
            if not index_members:
                types, members = defaultdict(set), defaultdict(list)
                for index, _ in scip_indexes:
                    for d in index.definitions:
                        native = d.native_id or ""
                        if native.startswith("local "):
                            continue
                        if native.endswith("#"):
                            name = _INDEX_TYPE.search(native)
                            if name:
                                types[(d.file, name[1].strip("`"))].add(native)
                            continue
                        member = _INDEX_MEMBER.search(native)
                        if member:
                            members[member[1]].append(
                                (member[2].strip("`"), d.file, d.line)
                            )
                index_members.append((types, members))
            types, members = index_members[0]
            symbols = types.get(
                (definition.file, definition.symbol.rsplit(".", 1)[-1]), ()
            )
            if len(symbols) != 1:
                return []
            return members.get(next(iter(symbols)), [])

        def members_of(definition, sending, bases_of, client=False):
            language, content, tree = parsed.get(definition.file, (None, None, None))

            def place(d, seen):
                """(tree, content, line, bases) of a declaration."""
                _, content, tree = parsed[d.file]
                return (
                    tree,
                    content,
                    d.line,
                    lambda: [
                        place(b, (*seen, b.id))
                        for b in bases_of(d)
                        if b.file in parsed and b.id not in seen
                    ],
                )

            found = wire_fields.members_for(
                readers,
                language,
                tree,
                content,
                definition.line,
                sending,
                place(definition, (definition.id,))[3] if tree is not None else None,
                resolver(definition.file),
            )
            if found is not None and not found[0] and scip_indexes:
                # A type that writes no members of its own: those the index
                # names as its members (properties of an object literal the
                # compiler works the type out from, as for a class built
                # from a schema object).
                extra = [
                    (member, line, member, file)
                    for member, file, line in derived(definition)
                ]
                if extra:
                    found = (extra, found[1])
            names = (
                mapped().get((definition.file, definition.line, sending))
                if client and found is not None
                else None
            )
            if names:
                found = (wire_fields.renamed(found[0], names), found[1])
            return found

        field_carried, field_unresolved, wire_marked = _carry_field_types(
            carried_roots,
            carried_edges,
            definitions,
            declaration,
            go_structs,
            None if scripts is None else scripts.compiler.fields,
            lambda: (
                ScipReferences(result, scip_indexes, root),
                {
                    c.file: (content, tree)
                    for c, content, tree in sources
                    if c.language == "python"
                },
            ),
            symbol_node,
            repo_url,
            relationships,
            members_of,
            None if scripts is None else scripts.compiler.field_parameters,
        )
        unread_counts = {}
        for item in unread:
            key = f"{item.kind}:{item.reason}"
            unread_counts[key] = unread_counts.get(key, 0) + 1
        handled = {r.declared_in for r in routes if r.declared_in}
        # An operation in several interfaces (several tags) counts once.
        for declared in sorted(
            {
                f"{operation.spec_file}:{operation.spec_line}"
                for operations in generated.values()
                for operation in operations
            }
            - handled
        ):
            # No controller in the repository overrides it.
            key = "openapi:operation_not_handled"
            unread_counts[key] = unread_counts.get(key, 0) + 1
        for reason, count in graphql_unread.items():
            unread_counts[f"graphql:{reason}"] = count
        for item in openapi_unread:
            key = f"openapi:{item.reason}"
            unread_counts[key] = unread_counts.get(key, 0) + 1
        for generator, item in generated_unread:
            key = f"{generator}:{item.reason}"
            unread_counts[key] = unread_counts.get(key, 0) + 1
        for item in gateway_unread:
            key = f"gateway:{item.reason}"
            unread_counts[key] = unread_counts.get(key, 0) + 1
        for _, _, kind, reason in grpc.unread:
            key = f"grpc_{kind}:{reason}"
            unread_counts[key] = unread_counts.get(key, 0) + 1
        for item in messaging_unread:
            key = f"{item.role}:{item.reason}"
            unread_counts[key] = unread_counts.get(key, 0) + 1
        request_status = {r.request_id: (r.status, r.reason) for r in resolutions}
        unread_sites = defaultdict(list)
        for item in unread:
            if item.kind in ("route", "request"):
                family = "HANDLES" if item.kind == "route" else "REQUESTS"
                unread_sites[(family, "http")].append(item.file)
            elif item.kind == "graphql":
                family = (
                    "REQUESTS" if item.reason in _GRAPHQL_CLIENT_UNREAD else "HANDLES"
                )
                unread_sites[(family, "graphql")].append(item.file)
        for file, _, kind, _ in grpc.unread:
            if kind == "server":
                unread_sites[("HANDLES", "grpc")].append(file)
        for item in messaging_unread:
            for family in _MESSAGING_UNREAD.get(item.role, ("PUBLISHES", "CONSUMES")):
                unread_sites[(family, "messaging")].append(item.file)
        # Places that look like a link no reader made, from the innermost
        # declaration around them (else the file).
        linked_lines = defaultdict(set)
        for item in [*routes, *requests, *endpoints, *environment_found]:
            linked_lines[item.file].add(item.line)
        suspect_found = suspect_sites.suspects(
            (
                (coverage.language, coverage.file, content, tree)
                for coverage, content, tree in sources
            ),
            linked_lines,
        )
        sequence_found = suspect_sites.sequence_collisions(_repository_paths(root))
        for suspect in sequence_found:
            if suspect.file not in languages_by_file:
                listed_documents[suspect.file] = sha256(
                    (root / suspect.file).read_bytes()
                ).hexdigest()
        suspect_found = [*suspect_found, *sequence_found]
        for suspect in suspect_found:
            point = (suspect.line, suspect.column)
            around = [
                d
                for d in enclosing[suspect.file]
                if (d.line, d.column) <= point <= (d.end_line, d.end_column)
            ]
            if around:
                source = symbol_node(max(around, key=lambda d: (d.line, d.column)).id)
            else:
                source = file_node(suspect.file)
            name = (
                f"{repo_url}::suspect::{suspect.file}::{suspect.line}::"
                f"{suspect.column}::{suspect.kind}"
            )
            nodes.append(
                NodeData(
                    ["SuspectSite"],
                    {
                        "qualified_name": name,
                        "repo_url": repo_url,
                        "kind": suspect.kind,
                        "text": suspect.text,
                        "file_path": suspect.file,
                        "line": suspect.line,
                        "column": suspect.column,
                    },
                )
            )
            relationships.append(
                RelationshipData(
                    "HAS_SUSPECT_SITE",
                    source[0],
                    {"qualified_name": source[1], "repo_url": repo_url},
                    ["SuspectSite"],
                    {"qualified_name": name, "repo_url": repo_url},
                    {
                        "evidence_type": "pattern_matched",
                        "rule_id": suspect_sites.RULES[suspect.kind].rule_id,
                    },
                )
            )
        # Literal collections (and deployment files) that list routes or
        # settings by name: a new route or setting of the same kind is
        # usually meant to join them.
        deployment_names = defaultdict(set)
        for unit in [*deployments.units, *dotenv.units]:
            if unit.from_files:
                for key, file, *_ in unit.from_files:
                    deployment_names[file].add(key)
            elif unit.label:
                file = unit.label.split(":", 1)[0]
                deployment_names[file].update(key for key, _ in unit.environment)
        listing_found = literal_listings.listings(
            literal_listings.collections(
                (
                    (coverage.language, coverage.file, content, tree)
                    for coverage, content, tree in sources
                )
            ),
            [(route_names[route.id], route.path) for route in routes],
            {
                node.properties["name"]: name
                for name, node in environment_nodes.items()
                if "EnvironmentVariable" in node.labels
            },
            sorted((file, sorted(names)) for file, names in deployment_names.items()),
        )
        for listing in listing_found:
            point = (listing.line, listing.column)
            around = [
                d
                for d in enclosing[listing.file]
                if (d.line, d.column) <= point <= (d.end_line, d.end_column)
            ]
            if around:
                source = symbol_node(max(around, key=lambda d: (d.line, d.column)).id)
            elif listing.file in languages_by_file:
                source = file_node(listing.file)
            else:
                # A deployment file no language tool reads: the listing
                # names its file, with no node to hold it.
                source = None
            name = (
                f"{repo_url}::listing::{listing.file}::{listing.line}::"
                f"{listing.column}::{listing.kind}"
            )
            nodes.append(
                NodeData(
                    ["Listing"],
                    {
                        "qualified_name": name,
                        "repo_url": repo_url,
                        "kind": listing.kind,
                        "source": listing.source,
                        "entries": list(listing.entries),
                        "file_path": listing.file,
                        "line": listing.line,
                        "end_line": listing.end_line,
                    },
                )
            )
            if source is not None:
                relationships.append(
                    RelationshipData(
                        "HAS_LISTING",
                        source[0],
                        {"qualified_name": source[1], "repo_url": repo_url},
                        ["Listing"],
                        {"qualified_name": name, "repo_url": repo_url},
                        _evidence(literal_listings.RULE),
                    )
                )
            target = (
                ["HttpRoute"] if listing.kind == "route" else ["EnvironmentVariable"]
            )
            for target_name, entry in listing.listed:
                relationships.append(
                    RelationshipData(
                        "LISTS",
                        ["Listing"],
                        {"qualified_name": name, "repo_url": repo_url},
                        target,
                        {"qualified_name": target_name, "repo_url": repo_url},
                        {"entry": entry, **_evidence(literal_listings.RULE)},
                    )
                )
        coverage_nodes = contract_coverage(
            repo_url,
            source_languages(
                self.repo_path,
                ("*",) if file_patterns is None else tuple(file_patterns),
                () if skip_patterns is None else tuple(skip_patterns),
            ),
            result.coverage,
            {
                ("HANDLES", "http"): [(r.file, None) for r in routes],
                ("REQUESTS", "http"): [
                    (q.file, *request_status.get(q.id, ("unresolved", None)))
                    for q in requests
                ],
                ("HANDLES", "grpc"): [(h.file, None) for h in grpc.handlers],
                ("REQUESTS", "grpc"): [
                    (grpc_calls[r.call_id].file, r.status) for r in grpc.resolutions
                ],
                ("HANDLES", "graphql"): [(r.file, None) for r in graphql_resolvers],
                ("REQUESTS", "graphql"): [
                    (r.file, graphql_status.get(id(r), "unresolved"))
                    for r in graphql_requests
                ],
                ("PUBLISHES", "messaging"): [
                    (e.file, None) for e in endpoints if e.role == "publish"
                ],
                ("CONSUMES", "messaging"): [
                    (e.file, None) for e in endpoints if e.role != "publish"
                ],
            },
            unread_sites,
        )
        nodes = (
            sorted(files.values(), key=lambda n: n.properties["qualified_name"])
            + sorted(symbols.values(), key=lambda n: n.properties["qualified_name"])
            + nodes
            + coverage_nodes
        )
        artifact = result.plain_fields("diagnostics", "coverage")
        diagnostics = artifact["diagnostics"]
        metadata = ToolExecutionMetadata(
            tool_name=self.metadata.name,
            tool_version=self.metadata.version,
            execution_time_seconds=time.monotonic() - started,
            languages_processed=sorted({c.language for c in result.coverage}),
            files_processed=len(result.coverage),
            errors=(
                [grammar_gaps.diagnostic_text(d) for d in diagnostics]
                if result.status == "failed"
                else []
            ),
            warnings=(
                [grammar_gaps.diagnostic_text(d) for d in diagnostics]
                if result.status != "failed"
                else []
            )
            + [grammar_gaps.diagnostic_text(gap) for gap in gaps]
            + (
                [
                    "typescript_facts_unread: the TypeScript compiler could not "
                    f"read {len(scripts.compiler.unread_files)} files "
                    f"({'; '.join(scripts.compiler.unread_reasons)}); their "
                    "names' values and types are left out"
                ]
                if scripts is not None and scripts.compiler.unread_files
                else []
            ),
            custom_metrics={
                "analysis_status": result.status,
                "model_tokens": 0,
                "snapshot_id": result.snapshot_id,
                "repository_id": result.repository_id,
                "coverage": artifact["coverage"],
                "diagnostics": diagnostics,
                "http_routes": len(routes),
                "listings": dict(
                    sorted(Counter(x.kind for x in listing_found).items())
                ),
                "suspect_sites": dict(
                    sorted(Counter(x.kind for x in suspect_found).items())
                ),
                "http_requests": len(requests),
                "http_request_resolution": dict(sorted(counts.items())),
                "unread": dict(sorted(unread_counts.items())),
                "gateway_routes": len(gateways),
                "payload_types": carried,
                "payload_types_unresolved": payload_unresolved,
                "payload_field_types": field_carried,
                "payload_types_wire_marked": wire_marked,
                # Types whose wire names a mapping function a request's
                # function uses gives (wire_fields.mapped_names).
                "payload_types_wire_mapped": len(mapping[0]) if mapping else 0,
                "payload_field_types_unresolved": field_unresolved,
                "message_endpoints": len(endpoints),
                **(
                    {"jelly_patterns_failed": library_failure}
                    if library_failure
                    else {}
                ),
                "message_destinations": len(topics),
                "typescript_facts_unread_files": (
                    len(scripts.compiler.unread_files) if scripts is not None else 0
                ),
                **({"go_gopath_packages": go_gopath} if go_gopath else {}),
                "test_source_files": test_files,
                "graphql_fields": len(graphql_fields),
                "graphql_requests": len(graphql_requests),
                "grpc_methods": len(grpc.index.methods),
                "grpc_handlers": len(grpc.handlers),
                "grpc_calls": len(grpc.calls),
                "grpc_call_resolution": dict(sorted(grpc_counts.items())),
                "jsonrpc_methods_served": len(served_names),
                "jsonrpc_requests": len(jsonrpc_requests),
                "jsonrpc_requests_unserved": jsonrpc_unserved,
                "grpc_methods_with_message_types": len(grpc_messages),
                "grpc_message_carriers": len(grpc_carriers),
                "proto_types": dict(
                    sorted(Counter(type(t).__name__ for t in grpc.proto_types).items())
                ),
                "grpc_proto_message_edges": proto_carried,
                "proto_generated_types": proto_generated,
                "proto_files": dict(sorted(grpc.proto_files.items())),
                "proto_readers": dict(
                    sorted(Counter(grpc.proto_readers.values()).items())
                ),
                "typescript_compiler": (
                    {
                        "files": len(scripts.compiler.programs),
                        "programs": len(set(scripts.compiler.programs.values())),
                        "rejected_configs": len(scripts.compiler.rejected_configs),
                        "names_failed": sum(scripts.compiler.failures.values()),
                    }
                    if scripts is not None
                    else {}
                ),
                "scope": "Spring MVC, Flask, FastAPI, Express and Go net/http "
                "routes; Feign, RestTemplate, WebClient, requests, httpx, Locust, "
                "fetch, axios, request, Go net/http and C# HttpClient requests with "
                "folded URLs, outside test source sets; services named by their "
                "Compose or Skaffold-built Kubernetes deployments, Locust --host "
                "read from them; requests linked to routes by service "
                "name and path template, never by traced values; gRPC "
                "methods from .proto files, their Go, Python, Java, Node and C# "
                "servers and stub calls, matched by proto service and rpc name",
            },
        )
        return StandardizedOutput(
            nodes=nodes, relationships=relationships, metadata=metadata
        )

    async def get_symbol_definitions(self):
        return {}
