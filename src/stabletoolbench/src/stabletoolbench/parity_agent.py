"""Harbor 0.26 custom agent using the same pinned CoT@1 trial runner."""
import asyncio
import json
import os
from pathlib import Path
import shlex
import threading

from harbor.agents.base import BaseAgent

from .adapter import REVISION, TASKS
from .parity import ChatCompletions, ToolIO, load_chain, run_trial


class StableToolBenchParityAgent(BaseAgent):
    def __init__(self, *args, upstream_dir=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.upstream_dir = Path(upstream_dir or os.environ["STB_UPSTREAM_DIR"])

    @staticmethod
    def name():
        return "stabletoolbench-cot"

    def version(self):
        return REVISION

    async def setup(self, environment):
        load_chain(self.upstream_dir)  # Fail before any model call if the pin is absent.

    async def run(self, instruction, environment, context):
        # Original query and schemas come from the trusted generated broker;
        # the CLI-oriented instruction wrapper must not change native prompts.
        listed = await environment.exec("stb-tool list", timeout_sec=30)
        if listed.return_code != 0:
            raise RuntimeError("Could not read StableToolBench tools")
        metadata = json.loads(listed.stdout)
        if metadata["query_id"] not in TASKS:
            raise ValueError("Only the five proposed parity tasks are supported")
        cancel = threading.Event()
        loop = asyncio.get_running_loop()
        pending = []

        def turn(message):
            if cancel.is_set():
                raise InterruptedError("Trial cancelled")
            command = "stb-tool turn " + shlex.quote(json.dumps(message))
            future = asyncio.run_coroutine_threadsafe(
                environment.exec(command, timeout_sec=300), loop)
            pending.append(future)
            if cancel.is_set():
                future.cancel()
            try:
                result = future.result(timeout=310)
                if result.return_code != 0:
                    raise RuntimeError("StableToolBench tool turn failed")
                return json.loads(result.stdout)
            finally:
                pending.remove(future)

        model_name = self.model_name or os.getenv("STB_AGENT_MODEL")
        if os.getenv("STB_AGENT_MODEL") and model_name != os.environ["STB_AGENT_MODEL"]:
            raise ValueError("Harbor model and STB_AGENT_MODEL must match exactly")
        model = ChatCompletions(model_name, os.getenv("STB_AGENT_BASE_URL"),
                                os.getenv("STB_AGENT_KEY"), cancel)
        io = ToolIO(metadata, turn)
        try:
            record = await asyncio.to_thread(run_trial, self.upstream_dir, model, io,
                                             self.logs_dir / "parity", "harbor", metadata["query_id"])
            context.metadata = record
            context.n_input_tokens = model.usage["prompt_tokens"]
            context.n_output_tokens = model.usage["completion_tokens"]
        finally:
            cancel.set()
            for future in list(pending):
                future.cancel()
