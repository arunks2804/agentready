# Backstage local setup (demo only — shut down after recording)

## Prerequisites
- Node.js 18+ (`node --version`)
- Yarn (`npm install -g yarn`)

## First-time setup (once)

```bash
npx @backstage/create-app@latest --skip-install
# When prompted: name it "novapay-portal"
cd novapay-portal
yarn install
```

Replace the generated `app-config.yaml` with the one in this folder:

```bash
cp /Users/arunsrinivas/workspace/agentready/samples/novapay/backstage-app-config.yaml app-config.yaml
```

## Run for the demo

```bash
cd novapay-portal
yarn dev
```

Opens at http://localhost:3000 — the NovaPay service catalog will show all 5 services.

## Shut down after recording

```bash
# Ctrl+C in the terminal running yarn dev
# That's it — nothing persists, no cleanup needed
```

## What AgentReady reads from Backstage

AgentReady's Gap Agent validates that each service has a `catalog-info.yaml` with:
- `agentready.io/service-id` — matches the service registered in AgentReady
- `agentready.io/coding-agent-tier` — 1, 2, or 3
- `agentready.io/jira-project` — the Jira project key
- `spec.owner` — team that owns the service
- `spec.dependsOn` — downstream dependencies (gap agent checks these are documented)
