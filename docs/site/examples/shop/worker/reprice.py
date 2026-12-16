import json
import os

import psycopg
from kafka import KafkaConsumer, KafkaProducer

producer = KafkaProducer(bootstrap_servers=os.environ["KAFKA_ADDR"])


def reprice(item_id: str, price: int) -> None:
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        conn.execute("UPDATE items SET price = %s WHERE id = %s", (price, item_id))
    announce(item_id)


def announce(item_id: str) -> None:
    producer.send("price-changed", json.dumps({"id": item_id}).encode())


def listen() -> None:
    consumer = KafkaConsumer("price-changed", bootstrap_servers=os.environ["KAFKA_ADDR"])
    for message in consumer:
        print("price changed", json.loads(message.value)["id"])
