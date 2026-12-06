# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Generate persona proposals using LLM based on project analysis."""

import logging
from typing import Dict, Any, Optional
from pathlib import Path
import json

from dokimi.artifacts import save_artifact
from dokimi.llm import LLM, ChatModel, Invoker, check_caller_provider
from dokimi.llm import LANGCHAIN_AVAILABLE
from dokimi.defaults import DEFAULT_GENERATOR_MODEL, DEFAULT_GENERATOR_PROVIDER

logger = logging.getLogger(__name__)


PERSONA_GENERATION_PROMPT = """You are an expert at identifying user personas for technical libraries and frameworks.

Given the following information about a software library, identify 5-8 distinct user personas who would use this library.

Library Information:
- Name: {library_name}
- Description: {description}
- Topics: {topics}

README Summary:
{readme_summary}

Use Cases:
{use_cases}

Common User Questions (from GitHub issues):
{common_questions}

API Patterns:
{api_patterns}

For each persona, provide:
1. **id**: lowercase_snake_case identifier
2. **name**: Human-readable name (e.g., "HPC Developer", "ML Engineer")
3. **description**: 1-2 sentence description of this user type
4. **skill_level**: One of: beginner, intermediate, advanced
5. **concerns**: List of 3-5 key concerns/priorities for this persona
6. **typical_questions**: List of 2-3 example questions this persona would ask

Respond ONLY with a valid JSON object in this exact format:
{{
  "personas": [
    {{
      "id": "hpc_developer",
      "name": "HPC Developer",
      "description": "High-performance computing specialist working on parallel algorithms for scientific computing and simulations.",
      "skill_level": "advanced",
      "concerns": ["performance optimization", "scalability", "NUMA awareness", "low overhead"],
      "typical_questions": [
        "How do I minimize task scheduling overhead?",
        "What's the best way to handle NUMA systems?",
        "How can I profile parallel performance?"
      ]
    }}
  ]
}}

Important:
- Make personas DISTINCT (different roles, skill levels, use cases)
- Be SPECIFIC to this library (not generic software developers)
- Focus on REAL user types based on the provided data
- Include a mix of skill levels (beginner, intermediate, advanced)
"""


_TEXT_FIELDS = ("id", "name", "description", "skill_level")
_LIST_FIELDS = ("concerns", "typical_questions")


def _typed(persona: Dict[str, Any]) -> Dict[str, Any]:
    """``persona`` with the types the personas schema holds: a text field the model gave as another
    value becomes text, a list field given as one value a one-item list (``None``: empty)."""
    out = dict(persona)
    for key in _TEXT_FIELDS:
        if not isinstance(out[key], str):
            out[key] = "" if out[key] is None else str(out[key])
    for key in _LIST_FIELDS:
        if not isinstance(out[key], list):
            out[key] = [] if out[key] is None else [out[key]]
    return out


class UnusableReply(ValueError):
    """The model answered, but the reply is not a persona document (not JSON, no ``personas``, a persona short of fields)."""


class ModelCallFailed(RuntimeError):
    """The model call itself raised (a provider error, a rate limit that outlasted the retries); ``error`` is what it raised."""

    def __init__(self, error: Exception) -> None:
        super().__init__(str(error))  # mutation-ok[delete-statement]: BaseException.__new__ already stores args=(error,), so str() of the exception is the same without this call
        self.error = error


#: Reply tokens assumed for the one generation call: 5-8 personas as JSON, a few hundred tokens each.
REPLY_TOKENS = 1500


def estimate_generation(library_name: str, analysis: Dict[str, Any], model: str, provider: str) -> Dict[str, Any]:
    """The one generation call's token count and list-price cost, priced before any call is made.

    ``usd`` is ``None`` when the model has no list price (a cap cannot be enforced on it). The
    prompt is counted at four characters a token, as the repo judge's estimate counts it.
    """
    from dokimi.llm_pricing import list_cost_usd

    prompt_tokens = len(PersonaGenerator.build_prompt(library_name, analysis)) // 4 + 1
    usd = list_cost_usd(model, provider, prompt_tokens, REPLY_TOKENS)
    return {"prompt_tokens": prompt_tokens, "reply_tokens": REPLY_TOKENS, "usd": usd}


def check_can_generate(provider: str) -> None:
    """Raise when the one generation call cannot be made with this provider; builds no client.

    The same checks ``PersonaGenerator`` makes first, so a dry run or a cap fails where the real run would.
    """
    if not LANGCHAIN_AVAILABLE:
        raise ImportError(
            "LLM dependencies not available. "
            "Install: pip install litellm"
        )
    check_caller_provider(provider)


class PersonaGenerator:
    """
    Generate persona proposals using LLM analysis.
    """
    
    def __init__(
        self, 
        model: str = DEFAULT_GENERATOR_MODEL,
        provider: str = DEFAULT_GENERATOR_PROVIDER,
        api_key: Optional[str] = None
    ):
        """
        Initialize persona generator.
        
        Args:
            model: Model name (e.g., "gpt-6.1-sol", "claude-sonnet-5-5")
            provider: LLM provider ("openai" or "anthropic")
            api_key: API key (optional, will use env var if not provided)
        """
        check_can_generate(provider)

        self.model = model
        self.provider = provider
        self.api_key = api_key

        self.llm: ChatModel = Invoker(LLM(model, provider, api_key))

        logger.info(f"Initialized PersonaGenerator with {provider}/{model}")
    
    def generate_personas(
        self, 
        library_name: str,
        analysis: Dict[str, Any],
        target_count: int = 5
    ) -> Dict[str, Any]:
        """
        Generate persona proposals based on project analysis.
        
        Args:
            library_name: Name of the library
            analysis: Analysis output from PersonaAnalyzer
            target_count: Target number of personas (will be adjusted to 5-8)
            
        Returns:
            Dictionary with generated personas:
            {
                "product": str,
                "generated_at": str,
                "model": str,
                "personas": [...]
            }
        """
        target_count = max(5, min(8, target_count))  # Clamp to 5-8
        prompt = self.build_prompt(library_name, analysis)

        logger.info(f"Generating {target_count} personas for {library_name}...")
        
        try:
            response = self.llm.invoke(prompt)
        except Exception as e:  # whatever a provider call raises is a failed model call
            raise ModelCallFailed(e) from e
        response_text = response.content or ""
        from dokimi.llm import extract_json_object
        try:
            personas_data = extract_json_object(response_text)
        except ValueError as e:
            if isinstance(e, json.JSONDecodeError):  # the only error whose reply was logged before
                logger.debug(f"Failed to parse LLM response as JSON: {e}")
                logger.debug(f"Response was: {response_text[:500]}")
            raise UnusableReply(str(e)) from e

        # Validate structure
        if "personas" not in personas_data:
            raise UnusableReply("Response missing 'personas' key")

        personas = personas_data["personas"]

        if not isinstance(personas, list):
            raise UnusableReply("'personas' must be a list")
        if not personas:
            raise UnusableReply("'personas' is empty")

        # Validate each persona
        required_fields = {"id", "name", "description", "skill_level", "concerns", "typical_questions"}
        for persona in personas:
            if not isinstance(persona, dict):
                raise UnusableReply(f"Persona must be an object, got {type(persona).__name__}")
            missing = required_fields - set(persona.keys())
            if missing:
                raise UnusableReply(f"Persona missing required fields: {missing}")

        personas = [_typed(persona) for persona in personas]
        result = {
            "product": library_name,
            "generated_at": self._get_timestamp(),
            "model": self.model,
            "provider": self.provider,
            "personas": personas
        }

        logger.info(f"✓ Generated {len(personas)} personas")
        return result
    
    @staticmethod
    def build_prompt(library_name: str, analysis: Dict[str, Any]) -> str:
        """The generation prompt for ``analysis`` (no model call; ``--dry-run`` prices it)."""
        readme_summary = PersonaGenerator._summarize_readme(analysis.get("readme_content", ""))
        use_cases_str = "\n".join(f"- {uc}" for uc in analysis.get("use_cases", [])[:10])
        questions_str = "\n".join(
            f"- {q}" for q in analysis.get("issues_analysis", {}).get("common_questions", [])[:10]
        )
        api_patterns_str = "\n".join(
            f"- {ap}" for ap in analysis.get("api_patterns", [])[:10]
        )
        topics_str = ", ".join(analysis.get("topics", []))

        return PERSONA_GENERATION_PROMPT.format(
            library_name=library_name,
            description=analysis.get("description", ""),
            topics=topics_str or "N/A",
            readme_summary=readme_summary or "N/A",
            use_cases=use_cases_str or "N/A",
            common_questions=questions_str or "N/A",
            api_patterns=api_patterns_str or "N/A"
        )

    @staticmethod
    def _summarize_readme(readme: str, max_length: int = 1000) -> str:
        """Extract first N chars of README for context."""
        if not readme:
            return ""
        
        # Take first 1000 chars, try to end at sentence boundary
        if len(readme) <= max_length:
            return readme
        
        truncated = readme[:max_length]
        last_period = truncated.rfind('.')
        if last_period > max_length * 0.7:  # Keep if at least 70% through
            return truncated[:last_period + 1]
        return truncated + "..."
    
    def _get_timestamp(self) -> str:
        """Get ISO format timestamp."""
        from datetime import datetime, timezone
        return datetime.now(timezone.utc).replace(tzinfo=None).isoformat() + "Z"
    
    def save_personas(self, personas: Dict[str, Any], output_path: Path):
        """Save generated personas as a ``personas`` artifact (``ArtifactValidationError`` if its schema refuses them)."""
        save_artifact("personas", personas, output_path)
        logger.info(f"✓ Saved {len(personas['personas'])} personas to {output_path}")
    
    def load_personas(self, input_path: Path) -> Dict[str, Any]:
        """Load personas from JSON file."""
        with open(input_path, 'r', encoding="utf-8") as f:
            return json.load(f)
