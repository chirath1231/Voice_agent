"""One voice session: WebRTC audio <-> Gemini Live (speech-to-speech),
configured by the voice agent (from MongoDB) whose link the caller opened."""

from __future__ import annotations

from loguru import logger
from pipecat.frames.frames import LLMRunFrame
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair
from pipecat.services.google.gemini_live.llm import GeminiLiveLLMService
from pipecat.transports.base_transport import TransportParams
from pipecat.transports.smallwebrtc.connection import SmallWebRTCConnection
from pipecat.transports.smallwebrtc.transport import SmallWebRTCTransport
from pipecat.utils.types import NOT_GIVEN
from pipecat.workers.runner import WorkerRunner

from .config import settings
from .prompts import opening_message, system_prompt
from .integrations import calendar_for_owner
from .tools import TOOLS, current_agent_id, current_calendar


async def run_bot(connection: SmallWebRTCConnection, agent: dict) -> None:
    current_agent_id.set(str(agent["_id"]))
    cal = await calendar_for_owner(agent["owner_id"]) if agent.get("calendar_enabled") else None
    current_calendar.set(cal)
    calendar_on = cal is not None
    # The prompt only promises booking when the tools are really there.
    agent = {**agent, "calendar_enabled": calendar_on}
    logger.info(f"Starting call with agent '{agent.get('name')}' ({agent['_id']}), calendar={calendar_on}")
    transport = SmallWebRTCTransport(
        webrtc_connection=connection,
        params=TransportParams(audio_in_enabled=True, audio_out_enabled=True),
    )

    llm_settings: dict = dict(
        system_instruction=system_prompt(agent),
        voice=agent.get("voice") or settings.voice,
        # None lets Gemini answer in whatever language the caller speaks.
        language=agent.get("language") or settings.language or None,
    )
    if settings.live_model:
        model = settings.live_model
        llm_settings["model"] = model if model.startswith("models/") else f"models/{model}"

    llm = GeminiLiveLLMService(
        api_key=settings.gemini_api_key,
        settings=GeminiLiveLLMService.Settings(**llm_settings),
    )

    context = LLMContext(
        [{"role": "user", "content": opening_message(agent)}],
        TOOLS if calendar_on else NOT_GIVEN,
    )
    user_aggregator, assistant_aggregator = LLMContextAggregatorPair(context)

    pipeline = Pipeline(
        [
            transport.input(),
            user_aggregator,
            llm,
            transport.output(),
            assistant_aggregator,
        ]
    )

    # RTVI (the protocol the Pipecat React client speaks: transcripts,
    # speaking events, send-text, server messages) is added automatically.
    worker = PipelineWorker(
        pipeline,
        params=PipelineParams(enable_metrics=True, enable_usage_metrics=True),
        idle_timeout_secs=300,
    )

    @transport.event_handler("on_client_connected")
    async def on_client_connected(transport, client):
        logger.info(f"Client connected: {connection.pc_id}")
        await worker.queue_frames([LLMRunFrame()])

    @transport.event_handler("on_client_disconnected")
    async def on_client_disconnected(transport, client):
        logger.info(f"Client disconnected: {connection.pc_id}")
        await worker.cancel()

    runner = WorkerRunner(handle_sigint=False)
    await runner.add_workers(worker)
    await runner.run()
