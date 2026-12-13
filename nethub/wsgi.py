import os

from .app import create_app

app = create_app()
if os.environ.get("NETHUB_BEHIND_PROXY") == "1":     # real client IPs for the login rate limiter
    from werkzeug.middleware.proxy_fix import ProxyFix
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
