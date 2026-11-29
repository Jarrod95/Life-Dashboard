"""Operator-only OAuth bootstrap and historical synchronisation."""
from datetime import datetime, time, timedelta
import json
import webbrowser

import click
from app.services import withings_sync as service
from app.integrations.withings_client import WithingsError


def register(app):
    @app.cli.group("withings")
    def group():
        """Manage local read-only Withings integration."""

    @group.command("authorize")
    def authorize():
        try:
            c = service.client()
            if service.bound_account():
                click.confirm("Reauthorize the existing Withings account only?", abort=True)
            url, state = c.authorization()
            click.echo("Open this URL in your own browser; do not share it.")
            click.echo(url)
            webbrowser.open(url)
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
    def sync(start, end, resume):
        try:
            result = service.sync(start.date() if start else service.today()-timedelta(days=1),
                end.date() if end else service.today(), resume=resume,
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
        ctx.invoke(sync, start=start or datetime.combine(service.start_day(), time.min), end=end, resume=True)

    @group.command("import-zip")
    @click.argument("path", type=click.Path(exists=True, dir_okay=False))
    def archive(path):
        try:
            click.echo(json.dumps(service.import_archive(path)))
        except (WithingsError, ValueError, OSError) as exc:
            raise click.ClickException(getattr(exc, "code", "archive_import_failed")) from None
