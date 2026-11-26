"""Run the service:  python -m app   (settings come from environment variables, see .env.example)."""
import uvicorn

from . import config

if __name__ == "__main__":
    trusted = config.TRUSTED_PROXIES
    uvicorn.run("app.main:app", host=config.HOST, port=config.PORT, proxy_headers=bool(trusted),
                forwarded_allow_ips=trusted or None, log_config=None, access_log=False, server_header=False)
