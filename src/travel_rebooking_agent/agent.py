"""ADK CLI discovery module (`adk web src` / `adk run src/travel_rebooking_agent`)."""

from travel_rebooking_agent.agents.app import build_adk_app

# Google ADK CLI (`adk web`, `adk run`, `adk api_server`, `adk eval`) discovers agents by
# importing `<package>/agent.py` and looking for top-level `app` and/or `root_agent` symbols.
app = build_adk_app()
root_agent = app.root_agent

__all__ = ["app", "root_agent"]
