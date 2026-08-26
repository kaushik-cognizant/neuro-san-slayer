"""Web search for SpireLore, via Anthropic's server-side search tool.

Replaces a `"toolbox": "anthropic_search"` reference that does not exist in this
neuro-san build. That reference failed at call time with a *warning* rather than
an error, so the network carried on and SpireLore truthfully reported it had no
search -- a silent capability loss. A coded tool fails loudly instead.

Uses the ANTHROPIC_API_KEY the rest of the project already needs; no extra
service, key or dependency.
"""

import logging
import os
from typing import Any
from typing import Dict
from typing import List
from typing import Union

from anthropic import APIStatusError
from anthropic import AsyncAnthropic
from neuro_san.interfaces.coded_tool import CodedTool

# Search synthesis is summarising retrieved text, not the damage math that
# SPIRE_VISION_MODEL feeds, so it does not need the heaviest model.
DEFAULT_MODEL = "claude-sonnet-5"
MAX_TOKENS = 2048
DEFAULT_MAX_USES = 3

SEARCH_TOOL = "web_search_20250305"

SYSTEM = """You are a research assistant for a Slay the Spire 2 coach.

Search the web and answer the question directly and briefly. Rules:
- Slay the Spire 2 is a different game from the original Slay the Spire. If a result is
  about the first game, say so explicitly rather than passing it off as the sequel.
- The game is in early access and is patched often. Prefer recent sources and say how
  recent they are.
- Quote exact numbers where you find them, and say when you could not find a number
  rather than estimating one.
"""


class WebSearch(CodedTool):
    """Answer a lookup by searching the web."""

    logger = logging.getLogger(__name__)

    async def async_invoke(self, args: Dict[str, Any], sly_data: Dict[str, Any]) -> Union[Dict[str, Any], str]:
        """
        :param args: Uses "query" -- the thing to look up.
        :param sly_data: Unused.
        :return: {"answer": ..., "sources": [...]} or a dict with an "error" key.
        """
        query: str = (args.get("query") or "").strip()
        if not query:
            return {"error": "no_query", "message": "WebSearch needs a 'query' to look up."}

        model = os.environ.get("SPIRE_SEARCH_MODEL", DEFAULT_MODEL)
        max_uses = int(os.environ.get("SPIRE_SEARCH_MAX_USES", DEFAULT_MAX_USES))

        client = AsyncAnthropic()
        try:
            response = await client.messages.create(
                model=model,
                max_tokens=MAX_TOKENS,
                system=SYSTEM,
                tools=[{"type": SEARCH_TOOL, "name": "web_search", "max_uses": max_uses}],
                messages=[{"role": "user", "content": query}],
            )
        except APIStatusError as error:
            self.logger.error("Web search failed for %r: %s", query, error)
            return {"error": "search_failed", "message": f"Could not search the web: {error}"}
        finally:
            await client.close()

        answer = "".join(block.text for block in response.content if block.type == "text").strip()
        sources = self._sources(response.content)

        if not answer:
            return {"error": "empty_answer", "message": f"The search returned nothing usable for {query!r}."}

        self.logger.info("WebSearch(%r) used %d source(s)", query, len(sources))
        return {"query": query, "answer": answer, "sources": sources}

    def _sources(self, content: Any) -> List[str]:
        """Collect the URLs the model actually cited, de-duplicated, in order."""
        seen: List[str] = []
        for block in content:
            for citation in getattr(block, "citations", None) or []:
                url = getattr(citation, "url", None)
                if url and url not in seen:
                    seen.append(url)
        return seen
