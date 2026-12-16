"""Amazon SQS and SNS: SDK requests in code, and Lambda functions that
CloudFormation, SAM and Serverless Framework templates subscribe."""

import asyncio
import importlib.util
import tempfile
import unittest
from pathlib import Path

from go_stubs import go_mod, go_stub_files, needs_go
from typescript_ready import needs_typescript

from deepthought.analysis.adapters.frameworks.aws_sdk import messaging as aws_messaging
from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool
from deepthought.core.tools.evidence import get_rule

READY = all(
    importlib.util.find_spec(m)
    for m in ("tree_sitter", "tree_sitter_go", "tree_sitter_python", "yaml")
)

TEMPLATE = """AWSTemplateFormatVersion: "2010-09-09"
Transform: AWS::Serverless-2016-10-31
Globals:
  Function:
    Timeout: 10
Resources:
  OrdersQueue:
    Type: AWS::SQS::Queue
    Properties:
      QueueName: orders
  AuditQueue:
    Type: AWS::SQS::Queue
  NoticesTopic:
    Type: AWS::SNS::Topic
    Properties:
      TopicName: !Sub "${AWS::StackName}-notices"
  NoticesToOrders:
    Type: AWS::SNS::Subscription
    Properties:
      Protocol: sqs
      TopicArn: !Ref NoticesTopic
      Endpoint: !GetAtt OrdersQueue.Arn
  Producer:
    Type: AWS::Serverless::Function
    Properties:
      CodeUri: producer/
      Handler: app.handler
      Runtime: python3.12
      Environment:
        Variables:
          QUEUE_URL: !Ref OrdersQueue
          TOPIC: !Ref NoticesTopic
  Worker:
    Type: AWS::Serverless::Function
    Properties:
      CodeUri: worker/
      Handler: index.handler
      Runtime: nodejs20.x
      Events:
        Orders:
          Type: SQS
          Properties:
            Queue: !GetAtt OrdersQueue.Arn
  Sender:
    Type: AWS::Serverless::Function
    Properties:
      CodeUri: sender/
      Handler: bootstrap
      Runtime: provided.al2023
      Environment:
        Variables:
          QUEUE_URL: !GetAtt AuditQueue.QueueUrl
  Auditor:
    Type: AWS::Serverless::Function
    Properties:
      CodeUri: audit/
      Handler: handlers.audit.consume
      Runtime: python3.12
  AuditMapping:
    Type: AWS::Lambda::EventSourceMapping
    Properties:
      EventSourceArn: !GetAtt AuditQueue.Arn
      FunctionName: !Ref Auditor
"""

PRODUCER = """import os

import boto3

sqs = boto3.client("sqs")
sns = boto3.client("sns")
resource = boto3.resource("sqs")
TOPIC = os.getenv("TOPIC")


def handler(event, context):
    sqs.send_message(QueueUrl=os.environ["QUEUE_URL"], MessageBody="x")
    sns.publish(TopicArn=TOPIC, Message="x")
    url = sqs.get_queue_url(QueueName="lookup")["QueueUrl"]
    sqs.send_message(QueueUrl=url, MessageBody="x")
    queue = resource.Queue("https://sqs.eu-west-1.amazonaws.com/123456789012/literal")
    queue.send_message(MessageBody="x")
    sqs.send_message(QueueUrl=os.environ["UNSET"], MessageBody="x")
"""

AUDIT = """def consume(event, context):
    return event
"""

WORKER = """const { SQSClient, SendMessageCommand } = require("@aws-sdk/client-sqs");

const client = new SQSClient({});

async function handler(event) {
  const params = {
    QueueUrl: "https://sqs.eu-west-1.amazonaws.com/123456789012/audit-log",
    MessageBody: "x",
  };
  await client.send(new SendMessageCommand(params));
}

exports.handler = handler;
"""

SENDER = """package main

import (
\t"context"
\t"os"

\t"github.com/aws/aws-lambda-go/lambda"
\t"github.com/aws/aws-sdk-go-v2/aws"
\t"github.com/aws/aws-sdk-go-v2/service/sqs"
)

var client = &sqs.Client{}

func handle(ctx context.Context) error {
\t_, err := client.SendMessage(ctx, &sqs.SendMessageInput{
\t\tQueueUrl:    aws.String(os.Getenv("QUEUE_URL")),
\t\tMessageBody: aws.String("x"),
\t})
\treturn err
}

func main() {
\tlambda.Start(handle)
}
"""

SERVERLESS = """service: notes
provider:
  name: aws
  runtime: nodejs20.x
custom:
  topicName: ${self:service}-${sls:stage}-notes
constructs:
  jobs:
    type: queue
    worker:
      handler: handler.work
functions:
  add:
    handler: handler.add
    environment:
      TOPIC_ARN: arn:aws:sns:${aws:region}:${aws:accountId}:${self:custom.topicName}
      JOBS_URL: ${construct:jobs.queueUrl}
  analyze:
    handler: handler.analyze
    events:
      - sns:
          topicName: ${self:custom.topicName}
"""

HANDLER = """import { SNSClient, PublishCommand } from "@aws-sdk/client-sns";
import { SQS } from "@aws-sdk/client-sqs";

const sns = new SNSClient({});
const sqs = new SQS({});

export async function add() {
  await sns.send(new PublishCommand({ TopicArn: process.env.TOPIC_ARN, Message: "x" }));
  await sqs.sendMessage({ QueueUrl: process.env.JOBS_URL, MessageBody: "x" });
}

export async function analyze() {}

export async function work() {}
"""

FILES = {
    **go_stub_files(),
    "template.yaml": TEMPLATE,
    "producer/app.py": PRODUCER,
    "audit/handlers/audit.py": AUDIT,
    "worker/index.js": WORKER,
    "sender/go.mod": go_mod(
        "sender",
        "github.com/aws/aws-lambda-go",
        "github.com/aws/aws-sdk-go-v2",
        "github.com/aws/aws-sdk-go-v2/service/sqs",
    ),
    "sender/main.go": SENDER,
    "notes/serverless.yml": SERVERLESS,
    "notes/handler.ts": HANDLER,
}


class NameTests(unittest.TestCase):
    def test_queue_names(self):
        self.assertEqual(
            aws_messaging.queue_name(
                "https://sqs.us-east-1.amazonaws.com/123456789012/orders.fifo"
            ),
            "orders.fifo",
        )
        self.assertEqual(
            aws_messaging.queue_name("http://localhost:4566/000000000000/jobs"),
            "jobs",
        )
        self.assertEqual(
            aws_messaging.queue_name("arn:aws:sqs:us-east-1:123456789012:jobs"), "jobs"
        )
        self.assertIsNone(aws_messaging.queue_name("orders"))
        self.assertIsNone(aws_messaging.queue_name("https://sqs.example.com/"))

    def test_topic_names(self):
        self.assertEqual(
            aws_messaging.topic_name("arn:aws:sns:us-east-1:123456789012:notices"),
            "notices",
        )
        self.assertEqual(
            aws_messaging.topic_name(
                "arn:aws:sns:${aws:region}:${aws:accountId}:notes-${sls:stage}"
            ),
            "notes-${sls:stage}",
        )
        # A subscription ARN names no topic.
        self.assertIsNone(
            aws_messaging.topic_name("arn:aws:sns:us-east-1:1:notices:5f1e-11")
        )


@unittest.skipUnless(READY, "tree-sitter grammars or PyYAML are not installed")
@needs_go
@needs_typescript
class AwsMessagingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        root = Path(cls.directory.name)
        for name, text in FILES.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        cls.output = asyncio.run(ServiceContractTool(root).analyze("r"))

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def test_edges(self):
        edges = sorted(
            (
                r.target_match["qualified_name"].split("::message-destination::")[-1],
                r.target_match["qualified_name"].split("::")[1],
                r.type,
                r.properties["client"],
                r.source_match["qualified_name"].split("::")[1],
                r.properties["line"],
            )
            for r in self.output.relationships
            if r.type in ("PUBLISHES", "CONSUMES")
        )
        self.maxDiff = None
        self.assertEqual(
            edges,
            sorted(
                [
                    # The template's queue without a QueueName is its logical id.
                    (
                        "AuditQueue",
                        "sqs",
                        "CONSUMES",
                        "aws-lambda",
                        "audit/handlers/audit.py",
                        1,
                    ),
                    (
                        "AuditQueue",
                        "sqs",
                        "PUBLISHES",
                        "aws-sdk-go",
                        "sender/main.go",
                        15,
                    ),
                    (
                        "audit-log",
                        "sqs",
                        "PUBLISHES",
                        "aws-sdk-js",
                        "worker/index.js",
                        10,
                    ),
                    ("jobs", "sqs", "CONSUMES", "aws-lambda", "notes/handler.ts", 14),
                    ("jobs", "sqs", "PUBLISHES", "aws-sdk-js", "notes/handler.ts", 9),
                    ("literal", "sqs", "PUBLISHES", "boto3", "producer/app.py", 17),
                    ("lookup", "sqs", "PUBLISHES", "boto3", "producer/app.py", 15),
                    (
                        "notes-${sls:stage}-notes",
                        "sns",
                        "CONSUMES",
                        "aws-lambda",
                        "notes/handler.ts",
                        12,
                    ),
                    (
                        "notes-${sls:stage}-notes",
                        "sns",
                        "PUBLISHES",
                        "aws-sdk-js",
                        "notes/handler.ts",
                        8,
                    ),
                    ("orders", "sqs", "CONSUMES", "aws-lambda", "worker/index.js", 5),
                    ("orders", "sqs", "PUBLISHES", "boto3", "producer/app.py", 12),
                    (
                        "${AWS::StackName}-notices",
                        "sns",
                        "CONSUMES",
                        "sns-subscription",
                        "worker/index.js",
                        5,
                    ),
                    (
                        "${AWS::StackName}-notices",
                        "sns",
                        "PUBLISHES",
                        "boto3",
                        "producer/app.py",
                        13,
                    ),
                ]
            ),
        )

    def test_unread(self):
        unread = self.output.metadata.custom_metrics["unread"]
        # UNSET is set by no function that runs the file.
        self.assertEqual(unread.get("publish:destination_from_environment"), 1)

    def test_rules(self):
        for rule_id in (
            "service-contracts.aws-boto3-send",
            "service-contracts.aws-sdk-js-send",
            "service-contracts.aws-sdk-go-send",
            "service-contracts.aws-lambda-consume",
            "service-contracts.aws-sns-to-sqs",
        ):
            self.assertEqual(get_rule(rule_id).evidence_type, "pattern_matched")


if __name__ == "__main__":
    unittest.main()


CDK_STACK = """import * as cdk from "aws-cdk-lib";
import { join } from "path";
import * as sqs from "aws-cdk-lib/aws-sqs";
import { Topic } from "aws-cdk-lib/aws-sns";
import * as lambda from "aws-cdk-lib/aws-lambda";
import { NodejsFunction } from "aws-cdk-lib/aws-lambda-nodejs";
import { SqsEventSource } from "aws-cdk-lib/aws-lambda-event-sources";
import * as subs from "aws-cdk-lib/aws-sns-subscriptions";

export class OrdersStack extends cdk.Stack {
  constructor(scope: cdk.App, id: string) {
    super(scope, id);
    const queue = new sqs.Queue(this, "OrdersQueue", { queueName: "orders" });
    const topic = new Topic(this, "Notices");
    const sender = new lambda.Function(this, "Sender", {
      code: lambda.Code.fromAsset(join(__dirname, "../functions")),
      handler: "sender.handler",
      runtime: lambda.Runtime.NODEJS_20_X,
      environment: { QUEUE_URL: queue.queueUrl },
    });
    sender.addEnvironment("TOPIC_ARN", topic.topicArn);
    const worker = new NodejsFunction(this, "Worker", {
      entry: join(__dirname, "..", "functions", "worker.ts"),
    });
    const source = new SqsEventSource(queue);
    worker.addEventSource(source);
    topic.addSubscription(new subs.SqsSubscription(queue));
  }
}
"""

CDK_SENDER = """const { SQSClient, SendMessageCommand } = require("@aws-sdk/client-sqs");
const { SNSClient, PublishCommand } = require("@aws-sdk/client-sns");

async function handler() {
  await new SQSClient({}).send(new SendMessageCommand({ QueueUrl: process.env.QUEUE_URL }));
  await new SNSClient({}).send(new PublishCommand({ TopicArn: process.env.TOPIC_ARN }));
}

exports.handler = handler;
"""

CDK_WORKER = """export async function handler(event: unknown) {
  return event;
}
"""

PYTHON_STACK = """from aws_cdk import Stack
from aws_cdk import aws_lambda as _lambda
from aws_cdk import aws_sqs as sqs
from aws_cdk.aws_lambda_event_sources import SqsEventSource


class JobsStack(Stack):
    def __init__(self, scope, construct_id):
        super().__init__(scope, construct_id)
        self.queue = sqs.Queue(self, "Jobs")
        self.events = SqsEventSource(self.queue)
        self.worker = _lambda.Function(
            self,
            "JobWorker",
            runtime=_lambda.Runtime.PYTHON_3_12,
            handler="app.consume",
            code=_lambda.Code.from_asset(path="src"),
            environment={"JOBS": self.queue.queue_url},
        )
        self.worker.add_event_source(self.events)
"""

PYTHON_WORKER = """import os

import boto3


def consume(event, context):
    boto3.client("sqs").send_message(QueueUrl=os.environ["JOBS"], MessageBody="x")
"""

CDK_FILES = {
    "app/cdk.json": "{}",
    "app/lib/orders-stack.ts": CDK_STACK,
    "app/functions/sender.js": CDK_SENDER,
    "app/functions/worker.ts": CDK_WORKER,
    "jobs/cdk.json": "{}",
    "jobs/stacks/jobs_stack.py": PYTHON_STACK,
    "jobs/src/app.py": PYTHON_WORKER,
}


@unittest.skipUnless(READY, "tree-sitter grammars or PyYAML are not installed")
@needs_typescript
class AwsCdkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        root = Path(cls.directory.name)
        for name, text in CDK_FILES.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        cls.output = asyncio.run(ServiceContractTool(root).analyze("r"))

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def test_edges(self):
        edges = sorted(
            (
                r.target_match["qualified_name"].split("::message-destination::")[-1],
                r.target_match["qualified_name"].split("::")[1],
                r.type,
                r.properties["client"],
                r.source_match["qualified_name"].split("::")[1],
            )
            for r in self.output.relationships
            if r.type in ("PUBLISHES", "CONSUMES")
        )
        self.maxDiff = None
        self.assertEqual(
            edges,
            sorted(
                [
                    ("Jobs", "sqs", "CONSUMES", "aws-lambda", "jobs/src/app.py"),
                    ("Jobs", "sqs", "PUBLISHES", "boto3", "jobs/src/app.py"),
                    # A topic without topicName is named by its construct id.
                    (
                        "Notices",
                        "sns",
                        "CONSUMES",
                        "sns-subscription",
                        "app/functions/worker.ts",
                    ),
                    (
                        "Notices",
                        "sns",
                        "PUBLISHES",
                        "aws-sdk-js",
                        "app/functions/sender.js",
                    ),
                    (
                        "orders",
                        "sqs",
                        "CONSUMES",
                        "aws-lambda",
                        "app/functions/worker.ts",
                    ),
                    (
                        "orders",
                        "sqs",
                        "PUBLISHES",
                        "aws-sdk-js",
                        "app/functions/sender.js",
                    ),
                ]
            ),
        )


EVENTS_TEMPLATE = """Transform: AWS::Serverless-2016-10-31
Resources:
  Shipper:
    Type: AWS::Serverless::Function
    Properties:
      CodeUri: shipping/
      Handler: app.ship
      Runtime: python3.12
      Events:
        Placed:
          Type: EventBridgeRule
          Properties:
            Pattern:
              source: [shop.orders]
              detail-type: [OrderPlaced]
  AuditQueue:
    Type: AWS::SQS::Queue
    Properties:
      QueueName: audit
  AuditRule:
    Type: AWS::Events::Rule
    Properties:
      EventPattern:
        source: [shop.orders]
      Targets:
        - Arn: !GetAtt AuditQueue.Arn
          Id: audit
  Auditor:
    Type: AWS::Serverless::Function
    Properties:
      CodeUri: audit/
      Handler: index.handler
      Runtime: nodejs20.x
      Events:
        Audit:
          Type: SQS
          Properties:
            Queue: !GetAtt AuditQueue.Arn
  Everything:
    Type: AWS::Serverless::Function
    Properties:
      CodeUri: audit/
      Handler: index.handler
      Runtime: nodejs20.x
      Events:
        All:
          Type: EventBridgeRule
          Properties:
            Pattern:
              account: ["123456789012"]
"""

ORDERS = """import boto3

events = boto3.client("events")


def place(order):
    kind = "OrderPlaced"
    if order.get("cancelled"):
        kind = "OrderCancelled"
    events.put_events(Entries=[{"Source": "shop.orders", "DetailType": kind, "Detail": "{}"}])


def refund(order):
    entry = {"Source": "shop.payments", "Detail": "{}"}
    entry["DetailType"] = "RefundIssued"
    events.put_events(Entries=[entry])
"""

SHIPPING = """def ship(event, context):
    return event
"""

AUDIT_HANDLER = """import { EventBridgeClient, PutEventsCommand } from "@aws-sdk/client-eventbridge";

export async function handler(event: unknown) {
  await new EventBridgeClient({}).send(
    new PutEventsCommand({ Entries: [{ Source: "shop.audit", DetailType: "Audited", Detail: "{}" }] }),
  );
}
"""

EVENT_FILES = {
    "template.yaml": EVENTS_TEMPLATE,
    "orders/app.py": ORDERS,
    "shipping/app.py": SHIPPING,
    "audit/index.ts": AUDIT_HANDLER,
}


class PatternTests(unittest.TestCase):
    def test_names(self):
        self.assertEqual(
            aws_messaging.pattern_names({"source": ["a", "b"], "detail-type": ["X"]}),
            ["a X", "b X"],
        )
        self.assertEqual(aws_messaging.pattern_names({"source": ["a"]}), ["a *"])
        self.assertEqual(aws_messaging.pattern_names('{"detail-type": ["X"]}'), ["* X"])
        # Matching by content, or matching every event, names nothing.
        self.assertEqual(aws_messaging.pattern_names({"source": [{"prefix": "a"}]}), [])
        self.assertEqual(aws_messaging.pattern_names({"account": ["1"]}), [])


@unittest.skipUnless(READY, "tree-sitter grammars or PyYAML are not installed")
@needs_typescript
class EventBridgeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        root = Path(cls.directory.name)
        for name, text in EVENT_FILES.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        cls.output = asyncio.run(ServiceContractTool(root).analyze("r"))

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def test_edges(self):
        edges = sorted(
            (
                r.target_match["qualified_name"].split("::message-destination::")[-1],
                r.target_match["qualified_name"].split("::")[1],
                r.type,
                r.properties["client"],
                r.source_match["qualified_name"].split("::")[1],
            )
            for r in self.output.relationships
            if r.type in ("PUBLISHES", "CONSUMES")
        )
        self.maxDiff = None
        self.assertEqual(
            edges,
            sorted(
                [
                    ("audit", "sqs", "CONSUMES", "aws-lambda", "audit/index.ts"),
                    # The rule leaves the detail type open: its queue's
                    # consumer receives each shop.orders event published.
                    (
                        "shop.orders *",
                        "eventbridge",
                        "CONSUMES",
                        "eventbridge-target",
                        "audit/index.ts",
                    ),
                    (
                        "shop.orders OrderCancelled",
                        "eventbridge",
                        "CONSUMES",
                        "eventbridge-target",
                        "audit/index.ts",
                    ),
                    (
                        "shop.orders OrderPlaced",
                        "eventbridge",
                        "CONSUMES",
                        "eventbridge-target",
                        "audit/index.ts",
                    ),
                    (
                        "shop.audit Audited",
                        "eventbridge",
                        "PUBLISHES",
                        "aws-sdk-js",
                        "audit/index.ts",
                    ),
                    (
                        "shop.orders OrderCancelled",
                        "eventbridge",
                        "PUBLISHES",
                        "boto3",
                        "orders/app.py",
                    ),
                    (
                        "shop.orders OrderPlaced",
                        "eventbridge",
                        "CONSUMES",
                        "aws-lambda",
                        "shipping/app.py",
                    ),
                    (
                        "shop.orders OrderPlaced",
                        "eventbridge",
                        "PUBLISHES",
                        "boto3",
                        "orders/app.py",
                    ),
                    (
                        "shop.payments RefundIssued",
                        "eventbridge",
                        "PUBLISHES",
                        "boto3",
                        "orders/app.py",
                    ),
                ]
            ),
        )

    def test_unread(self):
        unread = self.output.metadata.custom_metrics["unread"]
        # The rule that matches every event of the account.
        self.assertEqual(unread.get("consume:source_not_literal"), 1)
