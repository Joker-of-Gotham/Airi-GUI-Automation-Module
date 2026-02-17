"""LocalVision Task Agent — Single FastAPI service.

Architecture:
  FastAPI → Executor → Planner (Ollama) + Tools
"""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel

from src.config import get_settings
from src.llm import OllamaClient
from src.planner import Planner
from src.executor import Executor
import src.tools as tools

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
logger = logging.getLogger("localvision")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    logger.info("Starting LocalVision Task Agent")

    # Register all tools
    tools.register_all()

    # Initialize LLM client
    ollama = OllamaClient(
        base_url=settings.ollama_base_url,
        model=settings.ollama_model,
        timeout=settings.ollama_timeout,
        keep_alive=settings.ollama_keep_alive,
    )

    # Initialize components
    planner = Planner(ollama, desktop_path=settings.desktop_path)
    executor = Executor(planner=planner)

    app.state.ollama = ollama
    app.state.planner = planner
    app.state.executor = executor

    # Health check LLM
    if await ollama.health():
        logger.info("Ollama connection OK (%s)", settings.ollama_model)
    else:
        logger.warning("Ollama not reachable at %s", settings.ollama_base_url)

    logger.info("Ready. Tools: %d registered", len(tools.list_tools()))
    yield

    logger.info("Shutdown complete")


app = FastAPI(title="LocalVision Task Agent", version="0.1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


# ── Request/Response Models ──

class TaskRequest(BaseModel):
    instruction: str


class ToolCallRequest(BaseModel):
    tool: str
    args: dict[str, Any] = {}


# ── Routes ──

@app.get("/health")
async def health():
    return {"status": "ok", "tools": len(tools.list_tools())}


@app.get("/tools")
async def list_tools_route():
    return tools.list_tools()


@app.post("/tools/call")
async def call_tool(req: ToolCallRequest):
    result = tools.call(req.tool, **req.args)
    return {"tool": req.tool, "result": result}


@app.post("/task")
async def submit_task(req: TaskRequest, request: Request):
    """Submit a task for autonomous execution."""
    executor: Executor = request.app.state.executor
    result = await executor.run(req.instruction)
    return result


@app.post("/task/normalize")
async def normalize_task(req: TaskRequest, request: Request):
    """Normalize instruction to TaskSpec (debug endpoint)."""
    planner: Planner = request.app.state.planner
    return await planner.normalize(req.instruction)


@app.post("/task/plan")
async def plan_task(req: TaskRequest, request: Request):
    """Normalize + Plan (debug endpoint)."""
    planner: Planner = request.app.state.planner
    task_spec = await planner.normalize(req.instruction)
    plan = await planner.plan(task_spec)
    return {"task_spec": task_spec, "plan": plan}
