"""Thin client between the overlay and the running neuro-san server."""

import logging
import os
from dataclasses import dataclass
from dataclasses import field
from typing import Any
from typing import Callable
from typing import Dict
from typing import Optional

from neuro_san.client.agent_session_factory import AgentSessionFactory
from neuro_san.interfaces.agent_session import AgentSession
from neuro_san.message.processors.basic_message_processor import BasicMessageProcessor
from neuro_san.message.types.chat_message_type import ChatMessageType

LOGGER = logging.getLogger(__name__)

DEFAULT_AGENT = "spire_coach"
DEFAULT_HOST = "localhost"
DEFAULT_PORT = 8080

# What each agent is doing, in words the player cares about.
_FRIENDLY = {
    "ReadGameScreen": "reading the screen...",
    "ReadRunState": "checking your deck...",
    "DescribeSpecialists": "working out who to ask...",
    "CombatAdvisor": "working out the turn...",
    "DeckArchitect": "weighing the deck...",
    "MapRouter": "planning the route...",
    "SpireLore": "looking it up...",
    "WebSearch": "searching...",
    "SpireCoach": "thinking...",
}

# Message types worth surfacing as live progress. The server reports `type` as
# the enum *name*, but older builds send the int value, so both are accepted.
_PROGRESS_TYPES = frozenset(
    str(value)
    for member in (ChatMessageType.AGENT, ChatMessageType.AGENT_PROGRESS, ChatMessageType.AGENT_FRAMEWORK)
    for value in (member.name, int(member))
)


@dataclass
class Answer:
    """The result of one round trip to the agent network."""

    text: str
    ok: bool = True
    origin: str = ""
    token_accounting: Dict[str, Any] = field(default_factory=dict)


class SpireClient:
    """Talks to the spire_coach agent network over the neuro-san HTTP API.

    Keeps `chat_context` between calls so follow-up questions ("why not the
    other one?") work without re-sending the whole conversation.
    """

    def __init__(
        self,
        agent_name: Optional[str] = None,
        host: Optional[str] = None,
        port: Optional[int] = None,
        connect_timeout: float = 10.0,
    ) -> None:
        self.agent_name = agent_name or os.environ.get("SPIRE_AGENT_NAME", DEFAULT_AGENT)
        self.host = host or os.environ.get("NEURO_SAN_SERVER_HOST", DEFAULT_HOST)
        self.port = int(port or os.environ.get("NEURO_SAN_SERVER_HTTP_PORT", DEFAULT_PORT))
        self.connect_timeout = connect_timeout
        self._chat_context: Dict[str, Any] = {}
        self._session: Optional[AgentSession] = None
        self._last_status: str = ""

    def _get_session(self) -> AgentSession:
        if self._session is None:
            self._session = AgentSessionFactory().create_session(
                session_type="http",
                agent_name=self.agent_name,
                hostname=self.host,
                port=self.port,
                connect_timeout_in_seconds=self.connect_timeout,
            )
        return self._session

    def is_up(self) -> bool:
        """Cheap liveness probe against the agent's function endpoint."""
        try:
            self._get_session().function({})
            return True
        except Exception as error:  # any transport failure means "not ready"
            LOGGER.debug("Agent not reachable: %s", error)
            return False

    def reset(self) -> None:
        """Forget the conversation so far. Use when starting a new run."""
        self._chat_context = {}

    def ask(
        self,
        question: str,
        sly_data: Optional[Dict[str, Any]] = None,
        on_progress: Optional[Callable[[str], None]] = None,
    ) -> Answer:
        """Send one question and block until the network has compiled an answer.

        :param question: The player's question.
        :param sly_data: Side-channel payload -- the screenshot lives here so the
                         image never enters a coordinating agent's prompt.
        :param on_progress: Called with short status strings as agents report in.
        """
        request: Dict[str, Any] = {
            "user_message": {"type": ChatMessageType.HUMAN.name, "text": question},
            # The network takes a while to think. MAXIMAL streams the intermediate
            # agent messages so the overlay can show who is working rather than
            # sitting on a dead spinner.
            "chat_filter": {"chat_filter_type": "MAXIMAL"},
        }
        if self._chat_context:
            request["chat_context"] = self._chat_context
        if sly_data:
            request["sly_data"] = sly_data

        processor = BasicMessageProcessor()
        self._last_status = ""
        try:
            for chat_response in self._get_session().streaming_chat(request):
                response: Dict[str, Any] = chat_response.get("response", {})
                processor.process_message(response)
                if on_progress is not None:
                    self._report(response, on_progress)
        except Exception as error:
            LOGGER.exception("Chat failed")
            # A dropped stream can leave the server-side context inconsistent.
            self._session = None
            return Answer(text=f"Could not reach the coach: {error}", ok=False)

        self._chat_context = processor.get_chat_context() or {}
        answer = processor.get_compiled_answer() or "The coach returned an empty answer."
        return Answer(
            text=answer,
            ok=True,
            origin=str(processor.get_answer_origin() or ""),
            token_accounting=processor.get_token_accounting() or {},
        )

    def _report(self, response: Dict[str, Any], on_progress: Callable[[str], None]) -> None:
        """Turn an intermediate agent message into a one-line status update."""
        if str(response.get("type", "")) not in _PROGRESS_TYPES:
            return

        origin = response.get("origin") or []
        name = origin[-1].get("tool") if origin and isinstance(origin[-1], dict) else None
        if not name:
            return

        status = _FRIENDLY.get(name, f"{name}...")
        # MAXIMAL emits many messages per agent; only surface actual transitions.
        if status != self._last_status:
            self._last_status = status
            on_progress(status)


def sly_data_for(image_b64: str, media_type: str) -> Dict[str, Any]:
    """Build the sly_data payload carrying a screenshot to the vision tool."""
    return {"screenshot_b64": image_b64, "screenshot_media_type": media_type}
