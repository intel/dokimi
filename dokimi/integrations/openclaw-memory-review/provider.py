# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Send a single review request and return text and usage without retaining note contents."""

import json
import os

import boto3
from botocore.config import Config

MODELS = {
    "haiku": "us.anthropic.claude-haiku-5-5",
    "sonnet": "us.anthropic.claude-sonnet-5-5",
    "opus": "us.anthropic.claude-opus-5-5",
    "sol": "us.openai.gpt-6.2-sol",
}


def call(messages, model, *, response_schema):
    options = {}
    if response_schema is not None:
        definition = {"name": "memory_review", "schema": json.dumps(response_schema)}
        options["outputConfig"] = {
            "textFormat": {"type": "json_schema", "structure": {"jsonSchema": definition}}
        }
    client = boto3.client(
        "bedrock-runtime",
        region_name=os.getenv("AWS_REGION", "us-east-2"),
        config=Config(retries={"total_max_attempts": 1}, read_timeout=120),
    )
    reply = client.converse(
        modelId=MODELS[model],
        system=[{"text": messages[0]["content"]}],
        messages=[{"role": "user", "content": [{"text": messages[1]["content"]}]}],
        inferenceConfig={"maxTokens": 1200},
        **options,
    )
    if reply["stopReason"] != "end_turn":
        raise ValueError(f"review incomplete: {reply['stopReason']}")
    return {
        "text": "".join(block.get("text", "") for block in reply["output"]["message"]["content"]),
        "usage": reply["usage"],
    }
