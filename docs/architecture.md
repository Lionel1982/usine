# Architecture

This is the public, deliberately simplified view of Usine.

```text
Request → Ticket → Tasks and dependencies → Runs → Artifacts
             ↑              ↓                 ↓
         decisions     component registry   events / lineage
                            ↓
                Python · subprocess · Ollama · MCP
```

The request model describes the desired result. Planning turns it into tickets and executable tasks. Each task can select a component from its declared capability and machine requirements. Runs record attempts and outcomes; events provide a shared history for the CLI, dashboard and integrations. Artifacts are versioned results rather than unnamed files.

Quality checks and review are attached where the current production line supports them. They are not a universal guarantee for every component or media type.

The implementation is organized under `src/usine`: adapters, components, contracts, evidence, quality, recipes, repository integration and the web interface. SQLite is the local persistence layer and the standard library serves the dashboard.
