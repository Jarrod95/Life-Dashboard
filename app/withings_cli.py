"""Operator-only OAuth bootstrap and historical synchronisation."""
import json
import webbrowser
from datetime import datetime, time, timedelta

import click

from app.integrations.withings_client import WithingsError
from app.services import withings_sync as service


def register(app):
    @app.cli.group("withings")
    def group():
        """Manage local read-only Withings integration."""

    @group.command("authorize")
    @click.option("--method", type=click.Choice(["auto", "manual", "clipboard"]), default="auto",
                  show_default=True, help="Capture a local callback, paste privately, or read clipboard.")
    def authorize(method):
        try:
            c = service.client()
            if service.bound_account():
                click.confirm("Reauthorize the existing Withings account only?", abort=True)
            url, state = c.authorization()
            def open_browser():
                click.echo("Open this URL in a browser on this computer; do not share it.")
                click.echo(url)
                webbrowser.open(url)

            if method == "auto":
                from app.integrations.withings_oauth import CallbackReceiver
                with CallbackReceiver(c.redirect_uri, state) as receiver:
                    click.echo("Approve Withings access in the browser. Waiting up to 5 minutes; no paste needed.")
                    open_browser()
                    callback = receiver.wait()
            elif method == "clipboard":
                import subprocess
                open_browser()
                click.pause("Copy the full callback URL, then press any key here.")
                try:
                    callback = subprocess.check_output(
                        ["powershell.exe", "-NoProfile", "-Command", "Get-Clipboard -Raw"],
                        text=True, stderr=subprocess.DEVNULL).strip()
                except (OSError, subprocess.CalledProcessError):
                    raise WithingsError("clipboard_unavailable_use_manual") from None
            else:
                open_browser()
                callback = click.prompt("Paste the full redirected URL", hide_input=True)
            c.authorize_callback(callback, state, expected_account=service.bound_account())
            service.bind(c)
            click.echo("Authorized; encrypted token cache stored for the current Windows user.")
        except WithingsError as exc:
            raise click.ClickException(exc.code) from None

    @group.command("devices")
    def devices():
        """Verify provider device access without displaying identifiers."""
        try:
            c=service.client()
            service.bind(c)
            pages=list(c.pages("/v2/user","getdevice"))
            click.echo(json.dumps({"status":"success","pages":len(pages),"devices":sum(len(p.get("devices",[])) for p in pages)}))
        except WithingsError as exc:
            raise click.ClickException(exc.code) from None

    @group.command("status")
    def status():
        click.echo(json.dumps(service.status(), indent=2))

    @group.command("sync")
    @click.option("--from", "start", type=click.DateTime(formats=["%Y-%m-%d"]))
    @click.option("--to", "end", type=click.DateTime(formats=["%Y-%m-%d"]))
    @click.option("--resume", is_flag=True)
    @click.option("--batch-summaries", is_flag=True, help="Reuse monthly summaries for historical imports.")
    def sync(start, end, resume, batch_summaries):
        try:
            first = start.date() if start else service.today()-timedelta(days=1)
            last = end.date() if end else service.today()
            api = None
            if batch_summaries:
                from app.integrations.withings_history import HistoryClient
                api = HistoryClient(service.client(), first, last, service.tz())
            result = service.sync(first, last, resume=resume, api=api,
                progress=lambda d,k,s: click.echo(f"{d} {k}: {s}"))
            click.echo(json.dumps(result))
            if result["status"] != "success":
                raise click.ClickException("Sync not fully successful; inspect status and retry.")
        except (WithingsError, ValueError) as exc:
            raise click.ClickException(getattr(exc, "code", "invalid_date_or_payload")) from None

    @group.command("backfill")
    @click.option("--from", "start", type=click.DateTime(formats=["%Y-%m-%d"]))
    @click.option("--to", "end", type=click.DateTime(formats=["%Y-%m-%d"]))
    @click.pass_context
    def backfill(ctx, start, end):
        ctx.invoke(sync, start=start or datetime.combine(service.start_day(), time.min), end=end,
                   resume=True, batch_summaries=True)

    @group.command("import-zip")
    @click.argument("path", type=click.Path(exists=True, dir_okay=False))
    def archive(path):
        try:
            click.echo(json.dumps(service.import_archive(path)))
        except (WithingsError, ValueError, OSError) as exc:
            raise click.ClickException(getattr(exc, "code", "archive_import_failed")) from None
