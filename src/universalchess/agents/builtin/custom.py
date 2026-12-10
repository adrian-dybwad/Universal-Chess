# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Custom agent -- any OpenAI-compatible Chat Completions endpoint."""

from universalchess.agents.base import FIELD_MODEL_TEXT, AgentConfig
from universalchess.agents.openai_compatible import OpenAICompatibleAgent

# Documentation shown behind the agent card's "learn more" link. This agent has no
# vendor of its own -- the user supplies the endpoint -- so the useful reference is
# the Chat Completions API that endpoint has to implement to work here. It lives with
# this agent rather than in the shared transport, which stays free of vendor URLs.
CUSTOM_INFO_URL = "https://platform.openai.com/docs/api-reference/chat"


class CustomAgent(OpenAICompatibleAgent):
    """OpenAI-compatible agent pointed at a user-supplied base URL.

    Has no fixed endpoint (``requires_base_url``), and its models are
    endpoint-specific and unknown ahead of time, so the model is entered as free
    text rather than picked from a curated list (``model_field_kind``). There is
    no curated fallback list for the same reason.
    """

    id = "custom"
    name = "Custom (OpenAI-compatible)"
    description = "Any OpenAI-compatible Chat Completions endpoint at your base URL."
    info_url = CUSTOM_INFO_URL
    requires_base_url = True
    fallback_models = ()
    model_field_kind = FIELD_MODEL_TEXT

    def chat_base_url(self, config: AgentConfig) -> str:
        """Use the configured base URL (trailing slash trimmed)."""
        return config.base_url.rstrip("/")
