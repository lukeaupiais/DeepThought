"""Stand-ins for Go broker client modules, for tests that run go/types.

Each is the part of a client library's API the tests call, in a module
directory of its own; ``go_mod`` writes a go.mod that requires the modules
and replaces them with these directories, so the download and the
type checker read them without the network. ``needs_go`` skips a test where
the Go toolchain is not installed. The toolchain is required, so the skip is
TEMPORARY: it exists only because the offline acceptance sandbox does not yet
provision Go. Remove it once the acceptance jobs install Go and the sandbox
PATH carries it (#323, #344).
"""

import unittest

from deepthought.analysis.adapters.languages.go import facts as go_facts

needs_go = unittest.skipUnless(
    go_facts.toolchain(), "the Go toolchain is not installed"
)

STUBS = {
    "github.com/streadway/amqp": {
        "channel.go": """package amqp

type Table map[string]interface{}
type Publishing struct{ Body []byte }
type Delivery struct{ Body []byte }
type Queue struct {
\tName     string
\tMessages int
}
type Channel struct{}

func (c *Channel) ExchangeDeclare(name, kind string, durable, autoDelete, internal, noWait bool, args Table) error {
\treturn nil
}
func (c *Channel) QueueDeclare(name string, durable, autoDelete, exclusive, noWait bool, args Table) (Queue, error) {
\treturn Queue{}, nil
}
func (c *Channel) QueueBind(name, key, exchange string, noWait bool, args Table) error {
\treturn nil
}
func (c *Channel) Consume(queue, consumer string, autoAck, exclusive, noLocal, noWait bool, args Table) (<-chan Delivery, error) {
\treturn nil, nil
}
func (c *Channel) Publish(exchange, key string, mandatory, immediate bool, msg Publishing) error {
\treturn nil
}
func (c *Channel) PublishWithDeferredConfirmWithContext(ctx interface{}, exchange, key string, mandatory, immediate bool, msg Publishing) (interface{}, error) {
\treturn nil, nil
}
""",
    },
    "github.com/segmentio/kafka-go": {
        "kafka.go": """package kafka

import "context"

type Addr interface{}

func TCP(address ...string) Addr { return nil }

type Message struct {
\tTopic string
\tValue []byte
}
type Writer struct {
\tAddr  Addr
\tTopic string
}

func (w *Writer) WriteMessages(ctx context.Context, msgs ...Message) error { return nil }

type ReaderConfig struct {
\tBrokers     []string
\tTopic       string
\tGroupID     string
\tGroupTopics []string
}
type Reader struct{}

func NewReader(config ReaderConfig) *Reader { return nil }
""",
    },
    "github.com/IBM/sarama": {
        "sarama.go": """package sarama

import "context"

const OffsetNewest int64 = -1

type Encoder interface{}
type ByteEncoder []byte
type StringEncoder string
type ProducerMessage struct {
\tTopic string
\tValue Encoder
}
type SyncProducer interface {
\tSendMessage(msg *ProducerMessage) (int32, int64, error)
}
type PartitionConsumer interface{}
type Consumer interface {
\tConsumePartition(topic string, partition int32, offset int64) (PartitionConsumer, error)
}
type ConsumerGroupHandler interface{}
type ConsumerGroup interface {
\tConsume(ctx context.Context, topics []string, handler ConsumerGroupHandler) error
}
""",
    },
    "github.com/confluentinc/confluent-kafka-go/v2": {
        "kafka/kafka.go": """package kafka

type Event interface{}
type TopicPartition struct{ Topic *string }
type Message struct {
\tTopicPartition TopicPartition
\tValue          []byte
}
type Producer struct{}

func (p *Producer) Produce(msg *Message, deliveryChan chan Event) error { return nil }

type RebalanceCb func(*Consumer, Event) error
type Consumer struct{}

func (c *Consumer) SubscribeTopics(topics []string, cb RebalanceCb) error { return nil }
func (c *Consumer) Subscribe(topic string, cb RebalanceCb) error { return nil }
""",
    },
}
# Router libraries: the route registration API of each.
STUBS["github.com/gin-gonic/gin"] = {
    "gin.go": """package gin

type H map[string]any
type Context struct{}

func (c *Context) ShouldBindJSON(obj any) error { return nil }
func (c *Context) JSON(code int, obj any)        {}

type HandlerFunc func(*Context)

type IRoutes interface {
\tUse(...HandlerFunc) IRoutes
\tHandle(string, string, ...HandlerFunc) IRoutes
\tAny(string, ...HandlerFunc) IRoutes
\tMatch([]string, string, ...HandlerFunc) IRoutes
\tGET(string, ...HandlerFunc) IRoutes
\tPOST(string, ...HandlerFunc) IRoutes
\tPUT(string, ...HandlerFunc) IRoutes
\tPATCH(string, ...HandlerFunc) IRoutes
\tDELETE(string, ...HandlerFunc) IRoutes
\tHEAD(string, ...HandlerFunc) IRoutes
\tOPTIONS(string, ...HandlerFunc) IRoutes
}

type IRouter interface {
\tIRoutes
\tGroup(string, ...HandlerFunc) *RouterGroup
}

type RouterGroup struct{}

func (g *RouterGroup) Group(path string, handlers ...HandlerFunc) *RouterGroup { return g }
func (g *RouterGroup) Use(handlers ...HandlerFunc) IRoutes                    { return g }
func (g *RouterGroup) Handle(method, path string, handlers ...HandlerFunc) IRoutes { return g }
func (g *RouterGroup) Any(path string, handlers ...HandlerFunc) IRoutes       { return g }
func (g *RouterGroup) Match(methods []string, path string, handlers ...HandlerFunc) IRoutes {
\treturn g
}
func (g *RouterGroup) GET(path string, handlers ...HandlerFunc) IRoutes { return g }
func (g *RouterGroup) POST(path string, handlers ...HandlerFunc) IRoutes { return g }
func (g *RouterGroup) PUT(path string, handlers ...HandlerFunc) IRoutes { return g }
func (g *RouterGroup) PATCH(path string, handlers ...HandlerFunc) IRoutes { return g }
func (g *RouterGroup) DELETE(path string, handlers ...HandlerFunc) IRoutes { return g }
func (g *RouterGroup) HEAD(path string, handlers ...HandlerFunc) IRoutes { return g }
func (g *RouterGroup) OPTIONS(path string, handlers ...HandlerFunc) IRoutes { return g }

type Engine struct{ RouterGroup }

func New() *Engine                         { return &Engine{} }
func Default() *Engine                     { return &Engine{} }
func (e *Engine) Use(m ...HandlerFunc) IRoutes { return e }
func (e *Engine) Run(addr ...string) error { return nil }
""",
}
STUBS["github.com/labstack/echo/v4"] = {
    "echo.go": """package echo

type Context interface {
\tBind(i any) error
\tJSON(code int, i any) error
}
type HandlerFunc func(Context) error
type MiddlewareFunc func(HandlerFunc) HandlerFunc
type Route struct{}
type Echo struct{}
type Group struct{}

func New() *Echo { return &Echo{} }
func (e *Echo) Group(prefix string, m ...MiddlewareFunc) *Group { return &Group{} }
func (e *Echo) Any(path string, h HandlerFunc, m ...MiddlewareFunc) []*Route { return nil }
func (e *Echo) Add(method, path string, h HandlerFunc, m ...MiddlewareFunc) *Route { return nil }
func (e *Echo) Match(methods []string, path string, h HandlerFunc, m ...MiddlewareFunc) []*Route {
\treturn nil
}
func (e *Echo) Start(address string) error { return nil }
func (e *Echo) GET(path string, h HandlerFunc, m ...MiddlewareFunc) *Route { return nil }
func (e *Echo) POST(path string, h HandlerFunc, m ...MiddlewareFunc) *Route { return nil }
func (e *Echo) PUT(path string, h HandlerFunc, m ...MiddlewareFunc) *Route { return nil }
func (e *Echo) PATCH(path string, h HandlerFunc, m ...MiddlewareFunc) *Route { return nil }
func (e *Echo) DELETE(path string, h HandlerFunc, m ...MiddlewareFunc) *Route { return nil }
func (e *Echo) HEAD(path string, h HandlerFunc, m ...MiddlewareFunc) *Route { return nil }
func (e *Echo) OPTIONS(path string, h HandlerFunc, m ...MiddlewareFunc) *Route { return nil }
func (g *Group) Group(prefix string, m ...MiddlewareFunc) *Group { return g }
func (g *Group) Any(path string, h HandlerFunc, m ...MiddlewareFunc) []*Route { return nil }
func (g *Group) Add(method, path string, h HandlerFunc, m ...MiddlewareFunc) *Route { return nil }
func (g *Group) Match(methods []string, path string, h HandlerFunc, m ...MiddlewareFunc) []*Route {
\treturn nil
}
func (g *Group) GET(path string, h HandlerFunc, m ...MiddlewareFunc) *Route { return nil }
func (g *Group) POST(path string, h HandlerFunc, m ...MiddlewareFunc) *Route { return nil }
func (g *Group) PUT(path string, h HandlerFunc, m ...MiddlewareFunc) *Route { return nil }
func (g *Group) PATCH(path string, h HandlerFunc, m ...MiddlewareFunc) *Route { return nil }
func (g *Group) DELETE(path string, h HandlerFunc, m ...MiddlewareFunc) *Route { return nil }
func (g *Group) HEAD(path string, h HandlerFunc, m ...MiddlewareFunc) *Route { return nil }
func (g *Group) OPTIONS(path string, h HandlerFunc, m ...MiddlewareFunc) *Route { return nil }
""",
}
STUBS["github.com/go-chi/chi/v5"] = {
    "chi.go": """package chi

import "net/http"

type Router interface {
\tUse(middlewares ...func(http.Handler) http.Handler)
\tWith(middlewares ...func(http.Handler) http.Handler) Router
\tGroup(fn func(r Router)) Router
\tRoute(pattern string, fn func(r Router)) Router
\tMount(pattern string, h http.Handler)
\tHandle(pattern string, h http.Handler)
\tHandleFunc(pattern string, h http.HandlerFunc)
\tMethod(method, pattern string, h http.Handler)
\tMethodFunc(method, pattern string, h http.HandlerFunc)
\tGet(pattern string, h http.HandlerFunc)
\tPost(pattern string, h http.HandlerFunc)
\tPut(pattern string, h http.HandlerFunc)
\tPatch(pattern string, h http.HandlerFunc)
\tDelete(pattern string, h http.HandlerFunc)
\tHead(pattern string, h http.HandlerFunc)
\tOptions(pattern string, h http.HandlerFunc)
\tConnect(pattern string, h http.HandlerFunc)
\tTrace(pattern string, h http.HandlerFunc)
}

type Mux struct{}

func NewRouter() *Mux { return &Mux{} }
func NewMux() *Mux    { return &Mux{} }

func (m *Mux) ServeHTTP(w http.ResponseWriter, r *http.Request)            {}
func (m *Mux) Use(middlewares ...func(http.Handler) http.Handler)          {}
func (m *Mux) With(middlewares ...func(http.Handler) http.Handler) Router  { return m }
func (m *Mux) Group(fn func(r Router)) Router                              { return m }
func (m *Mux) Route(pattern string, fn func(r Router)) Router              { return m }
func (m *Mux) Mount(pattern string, h http.Handler)                        {}
func (m *Mux) Handle(pattern string, h http.Handler)                       {}
func (m *Mux) HandleFunc(pattern string, h http.HandlerFunc)               {}
func (m *Mux) Method(method, pattern string, h http.Handler)               {}
func (m *Mux) MethodFunc(method, pattern string, h http.HandlerFunc)       {}
func (m *Mux) Get(pattern string, h http.HandlerFunc) {}
func (m *Mux) Post(pattern string, h http.HandlerFunc) {}
func (m *Mux) Put(pattern string, h http.HandlerFunc) {}
func (m *Mux) Patch(pattern string, h http.HandlerFunc) {}
func (m *Mux) Delete(pattern string, h http.HandlerFunc) {}
func (m *Mux) Head(pattern string, h http.HandlerFunc) {}
func (m *Mux) Options(pattern string, h http.HandlerFunc) {}
func (m *Mux) Connect(pattern string, h http.HandlerFunc) {}
func (m *Mux) Trace(pattern string, h http.HandlerFunc) {}
""",
}
STUBS["github.com/gofiber/fiber/v2"] = {
    "app.go": """package fiber

type Ctx struct{}

func (c *Ctx) BodyParser(out any) error { return nil }
func (c *Ctx) JSON(data any) error      { return nil }
func (c *Ctx) Next() error              { return nil }

type Handler = func(*Ctx) error

type Router interface {
\tUse(args ...any) Router
\tAdd(method, path string, handlers ...Handler) Router
\tAll(path string, handlers ...Handler) Router
\tGroup(prefix string, handlers ...Handler) Router
\tRoute(prefix string, fn func(router Router), name ...string) Router
\tGet(path string, handlers ...Handler) Router
\tHead(path string, handlers ...Handler) Router
\tPost(path string, handlers ...Handler) Router
\tPut(path string, handlers ...Handler) Router
\tDelete(path string, handlers ...Handler) Router
\tConnect(path string, handlers ...Handler) Router
\tOptions(path string, handlers ...Handler) Router
\tTrace(path string, handlers ...Handler) Router
\tPatch(path string, handlers ...Handler) Router
}

type Config struct{}
type App struct{}
type Group struct{}

func New(config ...Config) *App { return &App{} }
func (app *App) Listen(addr string) error { return nil }
func (app *App) Use(args ...any) Router { return app }
func (app *App) Add(method, path string, handlers ...Handler) Router { return app }
func (app *App) All(path string, handlers ...Handler) Router { return app }
func (app *App) Group(prefix string, handlers ...Handler) Router { return &Group{} }
func (app *App) Route(prefix string, fn func(router Router), name ...string) Router { return app }
func (app *App) Get(path string, handlers ...Handler) Router { return app }
func (app *App) Head(path string, handlers ...Handler) Router { return app }
func (app *App) Post(path string, handlers ...Handler) Router { return app }
func (app *App) Put(path string, handlers ...Handler) Router { return app }
func (app *App) Delete(path string, handlers ...Handler) Router { return app }
func (app *App) Connect(path string, handlers ...Handler) Router { return app }
func (app *App) Options(path string, handlers ...Handler) Router { return app }
func (app *App) Trace(path string, handlers ...Handler) Router { return app }
func (app *App) Patch(path string, handlers ...Handler) Router { return app }
func (g *Group) Use(args ...any) Router { return g }
func (g *Group) Add(method, path string, handlers ...Handler) Router { return g }
func (g *Group) All(path string, handlers ...Handler) Router { return g }
func (g *Group) Group(prefix string, handlers ...Handler) Router { return g }
func (g *Group) Route(prefix string, fn func(router Router), name ...string) Router { return g }
func (g *Group) Get(path string, handlers ...Handler) Router { return g }
func (g *Group) Head(path string, handlers ...Handler) Router { return g }
func (g *Group) Post(path string, handlers ...Handler) Router { return g }
func (g *Group) Put(path string, handlers ...Handler) Router { return g }
func (g *Group) Delete(path string, handlers ...Handler) Router { return g }
func (g *Group) Connect(path string, handlers ...Handler) Router { return g }
func (g *Group) Options(path string, handlers ...Handler) Router { return g }
func (g *Group) Trace(path string, handlers ...Handler) Router { return g }
func (g *Group) Patch(path string, handlers ...Handler) Router { return g }
""",
}
STUBS["github.com/gofiber/fiber/v3"] = {
    "app.go": """package fiber

type Bind struct{}

func (b *Bind) Body(out any) error { return nil }

type Ctx interface {
\tBind() *Bind
\tJSON(data any, ctype ...string) error
\tNext() error
}

type Handler = func(Ctx) error

type Router interface {
\tUse(args ...any) Router
\tAdd(methods []string, path string, handler Handler, middleware ...Handler) Router
\tAll(path string, handler Handler, middleware ...Handler) Router
\tGroup(prefix string, handlers ...Handler) Router
\tRoute(path string) Register
\tGet(path string, handler Handler, middleware ...Handler) Router
\tHead(path string, handler Handler, middleware ...Handler) Router
\tPost(path string, handler Handler, middleware ...Handler) Router
\tPut(path string, handler Handler, middleware ...Handler) Router
\tDelete(path string, handler Handler, middleware ...Handler) Router
\tConnect(path string, handler Handler, middleware ...Handler) Router
\tOptions(path string, handler Handler, middleware ...Handler) Router
\tTrace(path string, handler Handler, middleware ...Handler) Router
\tPatch(path string, handler Handler, middleware ...Handler) Router
}

type Register interface {
\tAll(handler Handler, middleware ...Handler) Register
\tAdd(methods []string, handler Handler, middleware ...Handler) Register
\tRoute(path string) Register
\tGet(handler Handler, middleware ...Handler) Register
\tHead(handler Handler, middleware ...Handler) Register
\tPost(handler Handler, middleware ...Handler) Register
\tPut(handler Handler, middleware ...Handler) Register
\tDelete(handler Handler, middleware ...Handler) Register
\tConnect(handler Handler, middleware ...Handler) Register
\tOptions(handler Handler, middleware ...Handler) Register
\tTrace(handler Handler, middleware ...Handler) Register
\tPatch(handler Handler, middleware ...Handler) Register
}

type Config struct{}
type App struct{}
type Group struct{}

func New(config ...Config) *App { return &App{} }
func (app *App) Listen(addr string) error { return nil }
func (app *App) Use(args ...any) Router { return app }
func (app *App) Add(methods []string, path string, handler Handler, middleware ...Handler) Router {
\treturn app
}
func (app *App) All(path string, handler Handler, middleware ...Handler) Router { return app }
func (app *App) Group(prefix string, handlers ...Handler) Router { return &Group{} }
func (app *App) Route(path string) Register { return nil }
func (app *App) Get(path string, handler Handler, middleware ...Handler) Router { return app }
func (app *App) Head(path string, handler Handler, middleware ...Handler) Router { return app }
func (app *App) Post(path string, handler Handler, middleware ...Handler) Router { return app }
func (app *App) Put(path string, handler Handler, middleware ...Handler) Router { return app }
func (app *App) Delete(path string, handler Handler, middleware ...Handler) Router { return app }
func (app *App) Connect(path string, handler Handler, middleware ...Handler) Router { return app }
func (app *App) Options(path string, handler Handler, middleware ...Handler) Router { return app }
func (app *App) Trace(path string, handler Handler, middleware ...Handler) Router { return app }
func (app *App) Patch(path string, handler Handler, middleware ...Handler) Router { return app }
func (g *Group) Use(args ...any) Router { return g }
func (g *Group) Add(methods []string, path string, handler Handler, middleware ...Handler) Router {
\treturn g
}
func (g *Group) All(path string, handler Handler, middleware ...Handler) Router { return g }
func (g *Group) Group(prefix string, handlers ...Handler) Router { return g }
func (g *Group) Route(path string) Register { return nil }
func (g *Group) Get(path string, handler Handler, middleware ...Handler) Router { return g }
func (g *Group) Head(path string, handler Handler, middleware ...Handler) Router { return g }
func (g *Group) Post(path string, handler Handler, middleware ...Handler) Router { return g }
func (g *Group) Put(path string, handler Handler, middleware ...Handler) Router { return g }
func (g *Group) Delete(path string, handler Handler, middleware ...Handler) Router { return g }
func (g *Group) Connect(path string, handler Handler, middleware ...Handler) Router { return g }
func (g *Group) Options(path string, handler Handler, middleware ...Handler) Router { return g }
func (g *Group) Trace(path string, handler Handler, middleware ...Handler) Router { return g }
func (g *Group) Patch(path string, handler Handler, middleware ...Handler) Router { return g }
""",
}
STUBS["github.com/rabbitmq/amqp091-go"] = {
    "channel.go": STUBS["github.com/streadway/amqp"]["channel.go"].replace(
        "package amqp\n", "package amqp091\n", 1
    )
}
# protobuf-go's runtime, as far as protoc-gen-go's init uses it.
STUBS["google.golang.org/protobuf"] = {
    "runtime/protoimpl/impl.go": """package protoimpl

type DescBuilder struct {
\tGoPackagePath string
\tRawDescriptor []byte
\tNumEnums      int32
\tNumMessages   int32
\tNumExtensions int32
\tNumServices   int32
}

type EnumInfo struct{}
type MessageInfo struct{}

type TypeBuilder struct {
\tFile              DescBuilder
\tGoTypes           []any
\tDependencyIndexes []int32
\tEnumInfos         []EnumInfo
\tMessageInfos      []MessageInfo
}

type Out struct{}

func (tb TypeBuilder) Build() Out { return Out{} }
""",
}


STUBS["github.com/go-chi/render"] = {
    "render.go": """package render

import (
\t"io"
\t"net/http"
)

type Renderer interface {
\tRender(w http.ResponseWriter, r *http.Request) error
}
type Binder interface {
\tBind(r *http.Request) error
}

func JSON(w http.ResponseWriter, r *http.Request, v interface{})          {}
func Respond(w http.ResponseWriter, r *http.Request, v interface{})       {}
func Render(w http.ResponseWriter, r *http.Request, v Renderer) error     { return nil }
func Status(r *http.Request, status int)                                  {}
func Bind(r *http.Request, v Binder) error                                { return nil }
func Decode(r *http.Request, v interface{}) error                         { return nil }
func DecodeJSON(r io.Reader, v interface{}) error                         { return nil }
""",
}
STUBS["k8s.io/apimachinery"] = {
    "pkg/apis/meta/v1/types.go": """package v1

type TypeMeta struct {
\tKind       string `json:"kind,omitempty"`
\tAPIVersion string `json:"apiVersion,omitempty"`
}
type ObjectMeta struct {
\tName        string            `json:"name,omitempty"`
\tNamespace   string            `json:"namespace,omitempty"`
\tLabels      map[string]string `json:"labels,omitempty"`
\tAnnotations map[string]string `json:"annotations,omitempty"`
}

func (m *ObjectMeta) GetAnnotations() map[string]string  { return m.Annotations }
func (m *ObjectMeta) SetAnnotations(a map[string]string) { m.Annotations = a }
func (m *ObjectMeta) GetLabels() map[string]string       { return m.Labels }
func (m *ObjectMeta) SetLabels(l map[string]string)      { m.Labels = l }

type Object interface {
\tGetAnnotations() map[string]string
\tGetLabels() map[string]string
}

type ConditionStatus string

type Condition struct {
\tType    string          `json:"type"`
\tStatus  ConditionStatus `json:"status"`
\tReason  string          `json:"reason"`
\tMessage string          `json:"message"`
}
type LabelSelector struct {
\tMatchLabels map[string]string `json:"matchLabels,omitempty"`
}
""",
    "pkg/api/meta/conditions.go": """package meta

import metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"

func IsStatusConditionTrue(conditions []metav1.Condition, conditionType string) bool {
\treturn false
}
func SetStatusCondition(conditions *[]metav1.Condition, condition metav1.Condition) {}
""",
}
STUBS["k8s.io/api"] = {
    "core/v1/types.go": """package v1

import metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"

type EnvVar struct {
\tName  string `json:"name"`
\tValue string `json:"value,omitempty"`
}
type ContainerPort struct {
\tName          string `json:"name,omitempty"`
\tContainerPort int32  `json:"containerPort"`
}
type VolumeMount struct {
\tName      string `json:"name"`
\tMountPath string `json:"mountPath"`
\tSubPath   string `json:"subPath,omitempty"`
}
type Container struct {
\tName         string          `json:"name"`
\tImage        string          `json:"image,omitempty"`
\tEnv          []EnvVar        `json:"env,omitempty"`
\tPorts        []ContainerPort `json:"ports,omitempty"`
\tVolumeMounts []VolumeMount   `json:"volumeMounts,omitempty"`
}
type LocalObjectReference struct {
\tName string `json:"name,omitempty"`
}
type ConfigMapVolumeSource struct {
\tLocalObjectReference `json:",inline"`
}
type VolumeSource struct {
\tConfigMap *ConfigMapVolumeSource `json:"configMap,omitempty"`
}
type Volume struct {
\tName         string `json:"name"`
\tVolumeSource `json:",inline"`
}
type PodSpec struct {
\tContainers []Container `json:"containers"`
\tVolumes    []Volume    `json:"volumes,omitempty"`
}
type ConfigMap struct {
\tmetav1.TypeMeta   `json:",inline"`
\tmetav1.ObjectMeta `json:"metadata,omitempty"`
\tData              map[string]string `json:"data,omitempty"`
}
type PodTemplateSpec struct {
\tmetav1.ObjectMeta `json:"metadata,omitempty"`
\tSpec              PodSpec `json:"spec,omitempty"`
}
type ServicePort struct {
\tName string `json:"name,omitempty"`
\tPort int32  `json:"port"`
}
type ServiceSpec struct {
\tSelector map[string]string `json:"selector,omitempty"`
\tPorts    []ServicePort     `json:"ports,omitempty"`
}
type Pod struct {
\tmetav1.TypeMeta   `json:",inline"`
\tmetav1.ObjectMeta `json:"metadata,omitempty"`
\tSpec              PodSpec `json:"spec,omitempty"`
}
type Service struct {
\tmetav1.TypeMeta   `json:",inline"`
\tmetav1.ObjectMeta `json:"metadata,omitempty"`
\tSpec              ServiceSpec `json:"spec,omitempty"`
}
""",
    "core/v1/register.go": """package v1

const GroupName = ""
""",
    "apps/v1/register.go": """package v1

const GroupName = "apps"
""",
    "rbac/v1/register.go": """package v1

const GroupName = "rbac.authorization.k8s.io"
""",
    "rbac/v1/types.go": """package v1

import metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"

type PolicyRule struct {
\tVerbs     []string `json:"verbs"`
\tResources []string `json:"resources,omitempty"`
}
type ClusterRole struct {
\tmetav1.TypeMeta   `json:",inline"`
\tmetav1.ObjectMeta `json:"metadata,omitempty"`
\tRules             []PolicyRule `json:"rules"`
}
""",
    "apps/v1/types.go": """package v1

import (
\tcorev1 "k8s.io/api/core/v1"
\tmetav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
)

type DeploymentSpec struct {
\tSelector *metav1.LabelSelector  `json:"selector"`
\tTemplate corev1.PodTemplateSpec `json:"template"`
}
type Deployment struct {
\tmetav1.TypeMeta   `json:",inline"`
\tmetav1.ObjectMeta `json:"metadata,omitempty"`
\tSpec              DeploymentSpec `json:"spec,omitempty"`
}
""",
}


def stub_directory(path):
    return "gostubs/" + path.replace("/", "_")


def go_stub_files():
    """{relative path: text} of every stub module, under gostubs/."""
    files = {}
    for path, sources in STUBS.items():
        directory = stub_directory(path)
        files[f"{directory}/go.mod"] = f"module {path}\n\ngo 1.22\n"
        for name, text in sources.items():
            files[f"{directory}/{name}"] = text
    return files


def _version(path):
    """v0.0.0, or vN.0.0 for a module path ending in a major version /vN."""
    last = path.rpartition("/")[2]
    major = last[1:] if last[:1] == "v" and last[1:].isdigit() else "0"
    return f"v{major}.0.0"


def go_mod(module, *requires, depth=1):
    """A go.mod for ``module``, ``depth`` directories below the root,
    requiring the stub modules ``requires``."""
    up = "../" * depth
    lines = [f"module {module}", "", "go 1.22", ""]
    lines += [f"require {path} {_version(path)}" for path in requires]
    lines += [f"replace {path} => {up}{stub_directory(path)}" for path in requires]
    return "\n".join(lines) + "\n"


STUBS["github.com/julienschmidt/httprouter"] = {
    "router.go": """package httprouter

import "net/http"

type Params []struct{ Key, Value string }
type Handle func(http.ResponseWriter, *http.Request, Params)
type Router struct{}

func New() *Router { return &Router{} }

func (r *Router) GET(path string, handle Handle)                          {}
func (r *Router) POST(path string, handle Handle)                         {}
func (r *Router) DELETE(path string, handle Handle)                       {}
func (r *Router) Handle(method, path string, handle Handle)               {}
func (r *Router) Handler(method, path string, handler http.Handler)       {}
func (r *Router) HandlerFunc(method, path string, handler http.HandlerFunc) {}
"""
}

STUBS["github.com/pocketbase/pocketbase"] = {
    "tools/router/router.go": """package router

type Event struct{}

func (e *Event) JSON(status int, data any) error { return nil }
func (e *Event) BindBody(dst any) error           { return nil }

type Route[T any] struct{}

func (r *Route[T]) BindFunc(fs ...func(e T) error) *Route[T] { return r }

type RouterGroup[T any] struct{}

func (g *RouterGroup[T]) Group(prefix string) *RouterGroup[T]                { return g }
func (g *RouterGroup[T]) BindFunc(fs ...func(e T) error) *RouterGroup[T]     { return g }
func (g *RouterGroup[T]) Route(method, path string, action func(e T) error) *Route[T] {
\treturn nil
}
func (g *RouterGroup[T]) Any(path string, action func(e T) error) *Route[T]    { return nil }
func (g *RouterGroup[T]) GET(path string, action func(e T) error) *Route[T]    { return nil }
func (g *RouterGroup[T]) POST(path string, action func(e T) error) *Route[T]   { return nil }
func (g *RouterGroup[T]) DELETE(path string, action func(e T) error) *Route[T] { return nil }

type Router[T any] struct {
\t*RouterGroup[T]
}
""",
    "core/event.go": """package core

import "github.com/pocketbase/pocketbase/tools/router"

type RequestEvent struct {
\trouter.Event
}

type ServeEvent struct {
\tRouter *router.Router[*RequestEvent]
}
""",
}

STUBS["github.com/redis/go-redis/v9"] = {
    "redis.go": """package redis

import "context"

type IntCmd struct{}
type PubSub struct{}
type cmdable func(ctx context.Context, args ...interface{}) error

func (c cmdable) Publish(ctx context.Context, channel string, message interface{}) *IntCmd {
\treturn nil
}

type Client struct{ cmdable }

func NewClient(opt *Options) *Client { return &Client{} }

type Options struct{ Addr string }

func (c *Client) Subscribe(ctx context.Context, channels ...string) *PubSub { return nil }
func (c *Client) PSubscribe(ctx context.Context, channels ...string) *PubSub { return nil }

type StringCmd struct{}

func (c cmdable) Get(ctx context.Context, key string) *StringCmd { return nil }
func (c *StringCmd) Result() (string, error)                    { return "", nil }

type XAddArgs struct {
	Stream string
	Values interface{}
}
type XReadGroupArgs struct {
	Group    string
	Consumer string
	Streams  []string
}
type XStreamSliceCmd struct{}

func (c cmdable) XAdd(ctx context.Context, a *XAddArgs) *StringCmd { return nil }
func (c cmdable) XReadGroup(ctx context.Context, a *XReadGroupArgs) *XStreamSliceCmd {
	return nil
}
func (c cmdable) XAck(ctx context.Context, stream, group string, ids ...string) *IntCmd {
	return nil
}
func (c cmdable) XGroupCreateMkStream(ctx context.Context, stream, group, start string) *IntCmd {
	return nil
}
""",
}


STUBS["github.com/nats-io/nats.go"] = {
    "nats.go": """package nats

import "context"

type Msg struct {
\tSubject string
\tData    []byte
}
type MsgHandler func(msg *Msg)
type Subscription struct{}
type PubAck struct{}
type PubOpt interface{}
type SubOpt interface{}

type Conn struct{}

func Connect(url string) (*Conn, error) { return &Conn{}, nil }

func (nc *Conn) Publish(subj string, data []byte) error  { return nil }
func (nc *Conn) PublishMsg(m *Msg) error                  { return nil }
func (nc *Conn) Subscribe(subj string, cb MsgHandler) (*Subscription, error) {
\treturn nil, nil
}
func (nc *Conn) QueueSubscribe(subj, queue string, cb MsgHandler) (*Subscription, error) {
\treturn nil, nil
}
func (nc *Conn) RequestWithContext(ctx context.Context, subj string, data []byte) (*Msg, error) {
\treturn nil, nil
}
func (nc *Conn) JetStream() (JetStreamContext, error) { return nil, nil }

type JetStreamContext interface {
\tPublish(subj string, data []byte, opts ...PubOpt) (*PubAck, error)
\tSubscribe(subj string, cb MsgHandler, opts ...SubOpt) (*Subscription, error)
}

type ConsumerConfig struct {
\tDurable        string
\tFilterSubject  string
\tFilterSubjects []string
}
""",
    "micro/micro.go": """package micro

import nats "github.com/nats-io/nats.go"

type Request interface{ Respond([]byte) error }
type Handler interface{ Handle(Request) }
type HandlerFunc func(Request)

func (fn HandlerFunc) Handle(r Request) { fn(r) }

type EndpointOpt func(*endpointOpts) error
type endpointOpts struct{ subject string }

func WithEndpointSubject(subject string) EndpointOpt { return nil }

type EndpointConfig struct {
\tSubject string
\tHandler Handler
}
type Config struct {
\tName     string
\tVersion  string
\tEndpoint *EndpointConfig
}

type Group interface {
\tAddGroup(name string) Group
\tAddEndpoint(name string, handler Handler, opts ...EndpointOpt) error
}
type Service interface {
\tAddGroup(name string) Group
\tAddEndpoint(name string, handler Handler, opts ...EndpointOpt) error
\tStop() error
}

func AddService(nc *nats.Conn, config Config) (Service, error) { return nil, nil }
""",
    "jetstream/jetstream.go": """package jetstream

import "context"

type ConsumerConfig struct {
\tName           string
\tDurable        string
\tFilterSubject  string
\tFilterSubjects []string
}
type OrderedConsumerConfig struct {
\tFilterSubjects []string
}
type Consumer interface{}

type JetStream interface {
\tCreateOrUpdateConsumer(ctx context.Context, stream string, cfg ConsumerConfig) (Consumer, error)
\tOrderedConsumer(ctx context.Context, stream string, cfg OrderedConsumerConfig) (Consumer, error)
}
""",
}


STUBS["github.com/sourcegraph/jsonrpc2"] = {
    "jsonrpc2.go": """package jsonrpc2

import "context"

type CallOption interface{}

type Request struct {
\tMethod string
\tNotif  bool
}

type Conn struct{}

func (c *Conn) Call(ctx context.Context, method string, params, result interface{}, opts ...CallOption) error {
\treturn nil
}
func (c *Conn) Notify(ctx context.Context, method string, params interface{}, opts ...CallOption) error {
\treturn nil
}

type JSONRPC2 interface {
\tCall(ctx context.Context, method string, params, result interface{}, opts ...CallOption) error
\tNotify(ctx context.Context, method string, params interface{}, opts ...CallOption) error
\tClose() error
}
""",
}


STUBS["go.temporal.io/sdk"] = {
    "internal/internal.go": """package internal

import "context"

type StartWorkflowOptions struct {
\tID        string
\tTaskQueue string
}

type ChildWorkflowOptions struct{ TaskQueue string }

type ActivityOptions struct{ TaskQueue string }

type Client interface {
\tExecuteWorkflow(ctx context.Context, options StartWorkflowOptions, workflow interface{}, args ...interface{}) (interface{}, error)
}

type WorkerOptions struct{}

type Worker struct{}

func (w *Worker) RegisterWorkflow(w2 interface{}) {}

func NewWorker(c Client, taskQueue string, options WorkerOptions) *Worker { return &Worker{} }
""",
    "client/client.go": """package client

import "go.temporal.io/sdk/internal"

type StartWorkflowOptions = internal.StartWorkflowOptions
type Client = internal.Client
""",
    "workflow/workflow.go": """package workflow

import "go.temporal.io/sdk/internal"

type ActivityOptions = internal.ActivityOptions
type ChildWorkflowOptions = internal.ChildWorkflowOptions
""",
    "worker/worker.go": """package worker

import (
\t"go.temporal.io/sdk/client"
\t"go.temporal.io/sdk/internal"
)

type Options = internal.WorkerOptions

func New(c client.Client, taskQueue string, options Options) *internal.Worker {
\treturn internal.NewWorker(c, taskQueue, options)
}
""",
}

STUBS["github.com/hibiken/asynq"] = {
    "asynq.go": """package asynq

import "context"

type Task struct{}

func NewTask(typename string, payload []byte, opts ...interface{}) *Task { return &Task{} }

type Client struct{}

func (c *Client) Enqueue(task *Task, opts ...interface{}) (interface{}, error) {
\treturn nil, nil
}

type Handler interface {
\tProcessTask(context.Context, *Task) error
}

type ServeMux struct{}

func NewServeMux() *ServeMux { return &ServeMux{} }
func (mux *ServeMux) Handle(pattern string, handler Handler) {}
func (mux *ServeMux) HandleFunc(pattern string, handler func(context.Context, *Task) error) {
}
""",
}


STUBS["github.com/RichardKnop/machinery/v2"] = {
    "server.go": """package machinery

type Server struct{}

func (s *Server) RegisterTask(name string, taskFunc interface{}) error { return nil }
""",
    "tasks/signature.go": """package tasks

type Arg struct {
\tType  string
\tValue interface{}
}

type Signature struct {
\tName string
\tArgs []Arg
}
""",
}


STUBS["github.com/aws/aws-sdk-go-v2"] = {
    "aws/aws.go": """package aws

func String(v string) *string { return &v }
""",
}
STUBS["github.com/aws/aws-sdk-go-v2/service/sqs"] = {
    "sqs.go": """package sqs

import "context"

type Client struct{}
type SendMessageInput struct {
\tQueueUrl    *string
\tMessageBody *string
}
type SendMessageOutput struct{}
type ReceiveMessageInput struct {
\tQueueUrl *string
}
type ReceiveMessageOutput struct{}

func (c *Client) SendMessage(ctx context.Context, in *SendMessageInput) (*SendMessageOutput, error) {
\treturn nil, nil
}
func (c *Client) ReceiveMessage(ctx context.Context, in *ReceiveMessageInput) (*ReceiveMessageOutput, error) {
\treturn nil, nil
}
""",
}
STUBS["github.com/aws/aws-sdk-go-v2/service/sns"] = {
    "sns.go": """package sns

type PublishInput struct {
\tTopicArn  *string
\tTargetArn *string
\tMessage   *string
}
""",
}
STUBS["github.com/aws/aws-lambda-go"] = {
    "lambda/entry.go": """package lambda

func Start(handler interface{}) {}
""",
}


STUBS["github.com/ThreeDotsLabs/watermill"] = {
    "message/message.go": """package message

import "context"

type Message struct{}

func NewMessage(uuid string, payload []byte) *Message { return &Message{} }

type Publisher interface {
\tPublish(topic string, messages ...*Message) error
\tClose() error
}

type Subscriber interface {
\tSubscribe(ctx context.Context, topic string) (<-chan *Message, error)
\tClose() error
}

type HandlerFunc func(msg *Message) ([]*Message, error)
type NoPublishHandlerFunc func(msg *Message) error

type Handler struct{}

type Router struct{}

func (r *Router) AddHandler(
\thandlerName string,
\tsubscribeTopic string,
\tsubscriber Subscriber,
\tpublishTopic string,
\tpublisher Publisher,
\thandlerFunc HandlerFunc,
) *Handler {
\treturn nil
}

func (r *Router) AddNoPublisherHandler(
\thandlerName string,
\tsubscribeTopic string,
\tsubscriber Subscriber,
\thandlerFunc NoPublishHandlerFunc,
) *Handler {
\treturn nil
}

func (r *Router) AddConsumerHandler(
\thandlerName string,
\tsubscribeTopic string,
\tsubscriber Subscriber,
\thandlerFunc NoPublishHandlerFunc,
) *Handler {
\treturn nil
}
""",
    "components/cqrs/cqrs.go": """package cqrs

import "context"

type EventBus struct{}

func (b *EventBus) Publish(ctx context.Context, event any) error { return nil }
""",
}


STUBS["github.com/ThreeDotsLabs/watermill-kafka/v3"] = {
    "pkg/kafka/kafka.go": """package kafka

type Publisher struct{}

func NewPublisher() (*Publisher, error) { return &Publisher{}, nil }

func (p *Publisher) Publish(topic string, msgs ...any) error {
\treturn nil
}
""",
}


STUBS["github.com/dapr/go-sdk"] = {
    "client/client.go": """package client

import "context"

type Client interface {
\tPublishEvent(ctx context.Context, pubsubName, topicName string, data interface{}) error
\tPublishEvents(ctx context.Context, pubsubName, topicName string, events []interface{}) error
}

type SubscriptionOptions struct {
\tPubsubName string
\tTopic      string
}

func NewClient() (Client, error) { return nil, nil }
""",
    "service/common/type.go": """package common

import "context"

type Subscription struct {
\tPubsubName string
\tTopic      string
\tRoute      string
}

type TopicEvent struct{}

type TopicEventHandler func(ctx context.Context, e *TopicEvent) (bool, error)

type Service interface {
\tAddTopicEventHandler(sub *Subscription, fn TopicEventHandler) error
}
""",
}


STUBS["github.com/riverqueue/river"] = {
    "river.go": """package river

import "context"

type JobArgs interface{ Kind() string }

type Job[T JobArgs] struct{ Args T }

type Worker[T JobArgs] interface {
\tWork(ctx context.Context, job *Job[T]) error
}

type WorkerDefaults[T JobArgs] struct{}

type Workers struct{}

func NewWorkers() *Workers { return &Workers{} }

func AddWorker[T JobArgs](workers *Workers, worker Worker[T]) {}

func AddWorkerSafely[T JobArgs](workers *Workers, worker Worker[T]) error { return nil }

type InsertOpts struct{ Queue string }

type JobInsertResult struct{}

type Client[TTx any] struct{}

func (c *Client[TTx]) Insert(ctx context.Context, args JobArgs, opts *InsertOpts) (*JobInsertResult, error) {
\treturn nil, nil
}

type InsertManyParams struct {
\tArgs       JobArgs
\tInsertOpts *InsertOpts
}

func (c *Client[TTx]) InsertMany(ctx context.Context, params []InsertManyParams) ([]*JobInsertResult, error) {
\treturn nil, nil
}

func (c *Client[TTx]) InsertTx(ctx context.Context, tx TTx, args JobArgs, opts *InsertOpts) (*JobInsertResult, error) {
\treturn nil, nil
}

type PeriodicSchedule interface{ Next(int) int }

type PeriodicJobConstructor func() (JobArgs, *InsertOpts)

type PeriodicJobOpts struct{ RunOnStart bool }

type PeriodicJob struct{}

func PeriodicInterval(seconds int) PeriodicSchedule { return nil }

func NewPeriodicJob(schedule PeriodicSchedule, constructorFunc PeriodicJobConstructor, opts *PeriodicJobOpts) *PeriodicJob {
\treturn nil
}
""",
}

STUBS["github.com/Masterminds/squirrel"] = {
    "squirrel.go": """package squirrel

type SelectBuilder struct{}
type InsertBuilder struct{}
type UpdateBuilder struct{}
type DeleteBuilder struct{}
type StatementBuilderType struct{}

var StatementBuilder = StatementBuilderType{}

func Select(columns ...string) SelectBuilder { return SelectBuilder{} }
func Insert(into string) InsertBuilder      { return InsertBuilder{} }
func Update(table string) UpdateBuilder     { return UpdateBuilder{} }
func Delete(from string) DeleteBuilder      { return DeleteBuilder{} }

func (b StatementBuilderType) Select(columns ...string) SelectBuilder { return SelectBuilder{} }
func (b StatementBuilderType) Insert(into string) InsertBuilder      { return InsertBuilder{} }

func (b SelectBuilder) From(from string) SelectBuilder                       { return b }
func (b SelectBuilder) Join(join string, rest ...interface{}) SelectBuilder     { return b }
func (b SelectBuilder) LeftJoin(join string, rest ...interface{}) SelectBuilder { return b }
func (b SelectBuilder) Where(pred interface{}, args ...interface{}) SelectBuilder {
\treturn b
}
func (b InsertBuilder) Into(from string) InsertBuilder                    { return b }
func (b InsertBuilder) Columns(columns ...string) InsertBuilder           { return b }
func (b UpdateBuilder) Table(table string) UpdateBuilder                  { return b }
func (b UpdateBuilder) Set(column string, value interface{}) UpdateBuilder { return b }
func (b DeleteBuilder) From(from string) DeleteBuilder                    { return b }

type Eq map[string]interface{}

func (b SelectBuilder) ToSql() (string, []interface{}, error)                   { return "", nil, nil }
func (b UpdateBuilder) SetMap(clauses map[string]interface{}) UpdateBuilder    { return b }
func (b UpdateBuilder) Where(pred interface{}, args ...interface{}) UpdateBuilder { return b }
func (b UpdateBuilder) ToSql() (string, []interface{}, error)                   { return "", nil, nil }
""",
}

# A fork of squirrel under another path and package name.
STUBS["github.com/acme/sqlbuild"] = {
    "sqlbuild.go": STUBS["github.com/Masterminds/squirrel"]["squirrel.go"].replace(
        "package squirrel", "package sqlbuild"
    ),
}

# Named squirrel, but no query builder: no Insert, Update or Delete.
STUBS["github.com/other/squirrel"] = {
    "squirrel.go": """package squirrel

type Nest struct{}

func Select(names ...string) Nest { return Nest{} }

func (n Nest) From(tree string) Nest { return n }
""",
}

# A statement builder with no squirrel-shaped entry points: builder types
# whose Build returns the SQL text and its bind arguments, with methods named
# for the clauses that name a table (go-sqlbuilder's API, another path).
STUBS["github.com/acme/stmt"] = {
    "stmt.go": """package stmt

type JoinOption string

const InnerJoin JoinOption = "INNER"

type SelectBuilder struct{}
type InsertBuilder struct{}
type UpdateBuilder struct{}
type DeleteBuilder struct{}

func NewSelectBuilder() *SelectBuilder { return &SelectBuilder{} }
func NewInsertBuilder() *InsertBuilder { return &InsertBuilder{} }
func NewUpdateBuilder() *UpdateBuilder { return &UpdateBuilder{} }
func DeleteFrom(table ...string) *DeleteBuilder { return &DeleteBuilder{} }

func (b *SelectBuilder) Select(col ...string) *SelectBuilder { return b }
func (b *SelectBuilder) From(table ...string) *SelectBuilder { return b }
func (b *SelectBuilder) JoinWithOption(option JoinOption, table string, onExpr ...string) *SelectBuilder {
\treturn b
}
func (b *SelectBuilder) Where(andExpr ...string) *SelectBuilder      { return b }
func (b *SelectBuilder) Build() (sql string, args []interface{})     { return "", nil }
func (b *InsertBuilder) InsertInto(table string) *InsertBuilder      { return b }
func (b *InsertBuilder) Cols(col ...string) *InsertBuilder           { return b }
func (b *InsertBuilder) Values(value ...interface{}) *InsertBuilder  { return b }
func (b *InsertBuilder) Build() (sql string, args []interface{})     { return "", nil }
func (b *UpdateBuilder) Update(table ...string) *UpdateBuilder       { return b }
func (b *UpdateBuilder) Set(assignment ...string) *UpdateBuilder     { return b }
func (b *UpdateBuilder) Assign(field string, value interface{}) string { return "" }
func (b *UpdateBuilder) Build() (sql string, args []interface{})     { return "", nil }
func (b *DeleteBuilder) Build() (sql string, args []interface{}) { return "", nil }
""",
}

STUBS["github.com/jmoiron/sqlx"] = {
    "sqlx.go": """package sqlx

import "context"

type DB struct{}

func (db *DB) GetContext(ctx context.Context, dest interface{}, query string, args ...interface{}) error {
\treturn nil
}
func (db *DB) Select(dest interface{}, query string, args ...interface{}) error { return nil }
func (db *DB) Exec(query string, args ...interface{}) (interface{}, error)      { return nil, nil }

type Queryer interface {
\tExec(query string, args ...interface{}) (interface{}, error)
}

func Get(q Queryer, dest interface{}, query string, args ...interface{}) error { return nil }
""",
}

# Clause-named methods without a statement's bind arguments: a text
# formatter, not a statement builder.
STUBS["github.com/acme/textfmt"] = {
    "textfmt.go": """package textfmt

type Line struct{}

func New() *Line { return &Line{} }

func (l *Line) From(sender string) *Line { return l }
func (l *Line) String() string           { return "" }
""",
}

STUBS["github.com/doug-martin/goqu/v9"] = {
    "goqu.go": """package goqu

type SelectDataset struct{}
type InsertDataset struct{}
type UpdateDataset struct{}
type DeleteDataset struct{}
type Database struct{}

func From(table ...interface{}) *SelectDataset { return &SelectDataset{} }
func Insert(table interface{}) *InsertDataset  { return &InsertDataset{} }
func Update(table interface{}) *UpdateDataset  { return &UpdateDataset{} }
func Delete(table interface{}) *DeleteDataset  { return &DeleteDataset{} }

func (d *Database) From(from ...interface{}) *SelectDataset { return &SelectDataset{} }
func (d *Database) Insert(table interface{}) *InsertDataset { return &InsertDataset{} }

func (s *SelectDataset) Where(expressions ...interface{}) *SelectDataset { return s }
func (s *SelectDataset) LeftJoin(table interface{}, on interface{}) *SelectDataset {
\treturn s
}

type IdentifierExpression struct{}

func T(table string) IdentifierExpression                     { return IdentifierExpression{} }
func (i IdentifierExpression) As(alias interface{}) IdentifierExpression { return i }
""",
}


STUBS["github.com/jackc/pgxlisten"] = {
    "listen.go": """package pgxlisten

import "context"

type Handler interface {
\tHandleNotification(ctx context.Context, payload string) error
}

type Listener struct{}

func (l *Listener) Handle(channel string, handler Handler) {}

func (l *Listener) Listen(ctx context.Context) error { return nil }
""",
}

STUBS["github.com/gorilla/mux"] = {
    "mux.go": """package mux

import "net/http"

type Router struct{}
type Route struct{}

func NewRouter() *Router { return &Router{} }

func (r *Router) ServeHTTP(w http.ResponseWriter, req *http.Request) {}
func (r *Router) Handle(path string, handler http.Handler) *Route { return &Route{} }
func (r *Router) HandleFunc(path string, f func(http.ResponseWriter, *http.Request)) *Route {
\treturn &Route{}
}
func (r *Router) PathPrefix(tpl string) *Route { return &Route{} }
func (r *Router) Path(tpl string) *Route { return &Route{} }
func (r *Router) NewRoute() *Route { return &Route{} }
func (r *Router) Methods(methods ...string) *Route { return &Route{} }
func (r *Router) Use(mwf ...func(http.Handler) http.Handler) {}

func (r *Route) Subrouter() *Router { return &Router{} }
func (r *Route) PathPrefix(tpl string) *Route { return r }
func (r *Route) Path(tpl string) *Route { return r }
func (r *Route) Methods(methods ...string) *Route { return r }
func (r *Route) Handler(handler http.Handler) *Route { return r }
func (r *Route) HandlerFunc(f func(http.ResponseWriter, *http.Request)) *Route { return r }
func (r *Route) Name(name string) *Route { return r }
"""
}

STUBS["github.com/spf13/viper"] = {
    "viper.go": """package viper

type Viper struct{}

type DecoderConfig struct{ TagName string }
type DecoderConfigOption func(*DecoderConfig)

func New() *Viper                                     { return &Viper{} }
func ReadInConfig() error                             { return nil }
func Unmarshal(rawVal any, opts ...DecoderConfigOption) error { return nil }
func UnmarshalKey(key string, rawVal any, opts ...DecoderConfigOption) error { return nil }
func (v *Viper) ReadInConfig() error                  { return nil }
func (v *Viper) Unmarshal(rawVal any, opts ...DecoderConfigOption) error { return nil }
func (v *Viper) UnmarshalKey(key string, rawVal any, opts ...DecoderConfigOption) error { return nil }
""",
}

STUBS["github.com/eclipse/paho.mqtt.golang"] = {
    "client.go": """package mqtt

type Message interface{ Payload() []byte }

type MessageHandler func(Client, Message)

type Token interface{ Wait() bool }

type Client interface {
\tPublish(topic string, qos byte, retained bool, payload interface{}) Token
\tSubscribe(topic string, qos byte, callback MessageHandler) Token
\tAddRoute(topic string, callback MessageHandler)
}
""",
}

STUBS["github.com/eclipse/paho.golang"] = {
    "paho/client.go": """package paho

import "context"

type Publish struct {
\tTopic   string
\tPayload []byte
}

type SubscribeOptions struct{ Topic string }

type Subscribe struct{ Subscriptions []SubscribeOptions }

type Client struct{}

func (c *Client) Publish(ctx context.Context, p *Publish) (interface{}, error) { return nil, nil }

func (c *Client) Subscribe(ctx context.Context, s *Subscribe) (interface{}, error) { return nil, nil }
""",
}

STUBS["github.com/caarlos0/env/v11"] = {
    "env.go": """package env

type Options struct{ Prefix string }

func Parse(v interface{}) error { return nil }
func ParseWithOptions(v interface{}, opts Options) error { return nil }
func ParseAs[T any]() (T, error) { var t T; return t, nil }
""",
}

STUBS["github.com/zeromicro/go-zero"] = {
    "core/conf/config.go": """package conf

func MustLoad(path string, v any) {}
""",
}

STUBS["github.com/zeromicro/go-queue"] = {
    "kq/kq.go": """package kq

import "context"

type KqConf struct {
\tBrokers []string
\tGroup   string
\tTopic   string
\tOffset  string `json:",options=first|last,default=last"`
}

type ConsumeHandler interface {
\tConsume(ctx context.Context, key, value string) error
}

type MessageQueue interface {
\tStart()
\tStop()
}

type Pusher struct{}

func NewPusher(addrs []string, topic string) *Pusher { return &Pusher{} }

func (p *Pusher) Push(ctx context.Context, v string) error { return nil }

func MustNewQueue(c KqConf, handler ConsumeHandler) MessageQueue { return nil }

func NewQueue(c KqConf, handler ConsumeHandler) (MessageQueue, error) { return nil, nil }
""",
}


# A framework's configuration package that loads files for its callers: an
# interface whose Parse hands the value it is given to viper.
STUBS["github.com/acme/confkit"] = {
    "confkit.go": """package confkit

import "github.com/spf13/viper"

type Config interface {
\tParse(obj any) error
}

type file struct{ v *viper.Viper }

func Open(path string) (Config, error) {
\tv := viper.New()
\tif err := v.ReadInConfig(); err != nil {
\t\treturn nil, err
\t}
\treturn &file{v}, nil
}

func (f *file) Parse(obj any) error { return f.v.Unmarshal(obj) }
""",
}
