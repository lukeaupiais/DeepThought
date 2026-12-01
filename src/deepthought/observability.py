"""Libraries whose calls only observe a program: logging, metrics, tracing
and error reporting.

A value a program passes to such a call is written to a log, a metric or a
trace, not used: what the program does does not change with it. The impact
walk leaves code that does nothing else with a changed value out of its
places (``blast_radius``). A library counts by its package name as its
ecosystem's registry or module path gives it (the ``name`` of an
ExternalPackage node); a name ending in ``/`` covers every package under
it. Standard libraries are not ExternalPackages, so Go's ``log`` and
Python's ``logging`` are not read here.
"""

# (ecosystem, package name or prefix) -> what it does.
LIBRARIES = {
    "go": {
        "github.com/sirupsen/logrus": "logging",
        "go.uber.org/zap": "logging",
        "github.com/rs/zerolog": "logging",
        "k8s.io/klog": "logging",
        "k8s.io/klog/v2": "logging",
        "github.com/go-logr/logr": "logging",
        "github.com/go-logr/zapr": "logging",
        "github.com/go-logr/stdr": "logging",
        "github.com/bombsimon/logrusr/": "logging",
        "github.com/hashicorp/go-hclog": "logging",
        "github.com/inconshreveable/log15": "logging",
        "github.com/apex/log": "logging",
        "github.com/lmittmann/tint": "logging",
        "github.com/prometheus/client_golang": "metrics",
        "github.com/grpc-ecosystem/go-grpc-prometheus": "metrics",
        "github.com/armon/go-metrics": "metrics",
        "github.com/hashicorp/go-metrics": "metrics",
        "github.com/slok/go-http-metrics": "metrics",
        "go.opentelemetry.io/": "tracing",
        "github.com/opentracing/opentracing-go": "tracing",
        "github.com/uber/jaeger-client-go": "tracing",
        "github.com/openzipkin/zipkin-go": "tracing",
        "gopkg.in/DataDog/dd-trace-go.v1": "tracing",
        "github.com/DataDog/dd-trace-go/": "tracing",
        "github.com/getsentry/sentry-go": "errors",
    },
    "npm": {
        "winston": "logging",
        "pino": "logging",
        "pino-http": "logging",
        "bunyan": "logging",
        "loglevel": "logging",
        "log4js": "logging",
        "debug": "logging",
        "npmlog": "logging",
        "consola": "logging",
        "signale": "logging",
        "morgan": "logging",
        "prom-client": "metrics",
        "hot-shots": "metrics",
        "@opentelemetry/": "tracing",
        "opentracing": "tracing",
        "jaeger-client": "tracing",
        "dd-trace": "tracing",
        "@sentry/": "errors",
    },
    "python": {
        "structlog": "logging",
        "loguru": "logging",
        "prometheus-client": "metrics",
        "prometheus_client": "metrics",
        "statsd": "metrics",
        "opentelemetry-": "tracing",
        "ddtrace": "tracing",
        "sentry-sdk": "errors",
    },
}


def purpose(ecosystem, name):
    """What the package does when it only observes ("logging", "metrics",
    "tracing", "errors"), else None."""
    table = LIBRARIES.get(ecosystem or "", {})
    if not name:
        return None
    if name in table:
        return table[name]
    for prefix, found in table.items():
        if prefix.endswith(("/", "-")) and name.startswith(prefix):
            return found
    return None
