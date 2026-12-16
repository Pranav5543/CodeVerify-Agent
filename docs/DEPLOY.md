# Deploying CodeVerify Agent for ₹0

| Part | Where | Notes |
|---|---|---|
| Dashboard | Vercel (free) | Root directory `frontend` |
| Database | Neon Postgres (free) | Copy the connection string |
| API, worker, Redis, Docker sandbox, HTTPS | Oracle Cloud Always Free ARM VM | One `docker compose up` |

Redis runs on the VM rather than Upstash, because the job queue polls Redis constantly and would use
up Upstash's free daily command quota within hours.

## 1. Neon (database)

1. Create a project at neon.tech and copy the **connection string**. It looks like
   `postgresql://...neon.tech/neondb?sslmode=require`.
2. You'll put it in `.env` as `DATABASE_URL`. Tables are created automatically on deploy
   (`alembic upgrade head`).

## 2. Oracle Cloud VM

1. Create an Always Free account. Oracle places a temporary small hold on your card to verify identity.
2. Create an instance:
   - shape **VM.Standard.A1.Flex**, 2 OCPU and 12 GB RAM, image **Ubuntu 24.04 (aarch64)**;
   - add your SSH public key.

   If you see "Out of capacity", retry later or pick another availability domain.
3. In the VCN security list, open ingress TCP **80** and **443**.
4. SSH in and run:

```bash
sudo apt-get update && sudo apt-get install -y docker.io docker-compose-v2 git
sudo usermod -aG docker $USER && newgrp docker
sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 80 -j ACCEPT
sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 443 -j ACCEPT
sudo netfilter-persistent save
sudo mkdir -p /srv/codeverify/data && sudo chown $USER /srv/codeverify/data

git clone https://github.com/Pranav5543/codeverify-agent.git ~/codeverify-agent
cd ~/codeverify-agent
cp .env.example .env && nano .env      # fill in DATABASE_URL, ADMIN_TOKEN, API_DOMAIN, LLM keys

docker build -t codeverify-sandbox:latest -f infra/sandbox.Dockerfile infra
cd infra && docker compose --env-file ../.env up -d --build
```

5. `API_DOMAIN`: with no domain, use `api.<your-ip-with-dashes>.sslip.io` (for IP 140.1.2.3 that's
   `api.140-1-2-3.sslip.io`). Caddy gets a free HTTPS certificate automatically.
6. Check it's running: `curl https://$API_DOMAIN/api/health`.

## 3. Free LLM keys

Get at least one key and put it in `.env`:

- **Gemini:** Google AI Studio, then *Get API key*.
- **Groq:** console.groq.com.
- **Cerebras:** cloud.cerebras.ai.
- **xAI (Grok):** console.x.ai.
- **OpenRouter:** openrouter.ai.

Copy exact model ids from each console into `LLM_FAST_MODELS` and `LLM_STRONG_MODELS`. Model names
change often.

## 4. Vercel (dashboard)

1. Import the GitHub repo and set the **Root Directory** to `frontend`.
2. Add the environment variable `NEXT_PUBLIC_API_URL=https://<API_DOMAIN>`.
3. Deploy, then add the Vercel URL to `CORS_ORIGINS` in the VM's `.env` and run
   `docker compose up -d` again.

## 5. Auto-deploy (optional)

In GitHub, go to the repo's Settings → Secrets and add `VM_HOST`, `VM_USER` and `VM_SSH_KEY`.
Every push to `main` that passes CI then redeploys the VM (`.github/workflows/deploy.yml`).

## Operations

- Logs: `docker compose logs -f worker`
- Interrupted scans are re-queued automatically when the worker restarts.
- Clones are cached in `/srv/codeverify/data/clones` and can be deleted at any time.
- Public scans are limited by `PUBLIC_SCANS_PER_DAY` and capped at 30 functions. Admin requests
  (`x-admin-token` header) aren't capped.
