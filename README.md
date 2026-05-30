# TripPlanner

Ontology-driven itinerary customization agent with a five-zone unified view (Operation Ontology x Data Ontology x Database).

## Launch

```bash
python trip_planner_server.py
```

Open http://localhost:8800/ for the agent chat view, or http://localhost:8800/trip_planner_unified.html for the unified data-flow view.

The server uses Python stdlib only (no pip install needed). Requires Python 3.9+.

## Configuration

LLM endpoint settings live in `agent_config.py`. Override via environment variables:

```bash
export KUAIPAO_API_KEY="sk-..."
export KUAIPAO_BASE_URL="https://kuaipao.ai/v1"
export KUAIPAO_MODEL="gpt-5.4"
```

To change the server port:

```bash
export TRIP_PLANNER_PORT=9000
```
