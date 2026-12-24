"""
Aster MCP CLI

Commands: config, list, start, stop, status, test, backup
"""

import os
import sys
import json
import time
import signal
import logging
from pathlib import Path
from typing import Optional

import click

from . import __version__
from .config import ConfigManager
from .simple_server import SimpleAsterMCPServer
from .client import AsterClient
from .v3_client import AsterClientV3

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)


@click.group()
@click.version_option(version=__version__)
@click.option("--verbose", "-v", is_flag=True, help="Enable verbose logging")
def cli(verbose: bool) -> None:
    """Aster MCP Server - Aster futures MCP service"""
    if verbose:
        logging.getLogger().setLevel(logging.DEBUG)


@cli.command()
@click.option("--account-id", help="Account ID to configure")
@click.option("--auth-type", type=click.Choice(["hmac", "v3"]), default="hmac",
              help="Auth method: hmac (API Key/Secret) or v3 (EIP-712 key signature)")
def config(account_id: Optional[str], auth_type: str) -> None:
    """Configure API keys and accounts. v3 uses user/signer/private_key for the pro API"""
    try:
        cm = ConfigManager()
        if account_id:
            accounts = cm.list_accounts()
            if account_id in accounts and not click.confirm(f"Account {account_id} already exists. Overwrite?"):
                return
            base_url = click.prompt("Base URL", default="https://fapi.asterdex.com", show_default=True)
            description = click.prompt("Account description (optional)", default="", show_default=False)

            if auth_type == "v3":
                user = click.prompt("User (main account wallet address)", hide_input=False)
                signer = click.prompt("Signer (API wallet address)", hide_input=False)
                private_key = click.prompt("Private Key (signer private key)", hide_input=True)
                if account_id in accounts:
                    if cm._config["accounts"][account_id].get("auth_type") == "eip712":
                        cm.update_account_v3(account_id, user=user, signer=signer, private_key=private_key,
                                            base_url=base_url, description=description)
                        click.echo(f"✓ V3 account {account_id} updated")
                    else:
                        cm.remove_account(account_id)
                        cm.add_account_v3(account_id, user, signer, private_key, base_url=base_url, description=description)
                        click.echo(f"✓ Switched to V3 account {account_id}")
                else:
                    cm.add_account_v3(account_id, user, signer, private_key, base_url=base_url, description=description)
                    click.echo(f"✓ V3 account {account_id} added")
            else:
                api_key = click.prompt("API Key", hide_input=False)
                api_secret = click.prompt("API Secret", hide_input=True)
                if account_id in accounts:
                    if cm._config["accounts"][account_id].get("auth_type") == "eip712":
                        cm.remove_account(account_id)
                        cm.add_account(account_id, api_key, api_secret, base_url=base_url, description=description)
                        click.echo(f"✓ Switched to HMAC account {account_id}")
                    else:
                        cm.update_account(account_id, api_key=api_key, api_secret=api_secret, base_url=base_url, description=description)
                        click.echo(f"✓ Account {account_id} updated")
                else:
                    cm.add_account(account_id, api_key, api_secret, base_url=base_url, description=description)
                    click.echo(f"✓ Account {account_id} added")
            if click.confirm("Test the connection?", default=True):
                _test_connection(account_id)
        else:
            _interactive_setup(cm)
    except Exception as e:
        click.echo(f"Configuration failed: {e}", err=True)
        sys.exit(1)


def _interactive_setup(cm: ConfigManager) -> None:
    click.echo("=== Aster MCP configuration wizard ===\n")
    auth_choice = click.prompt("Auth method", type=click.Choice(["hmac", "v3"]), default="hmac")
    while True:
        account_id = click.prompt("Account ID (e.g. main)", default="main").strip() or "main"
        if account_id in cm.list_accounts() and not click.confirm(f"Account {account_id} already exists. Overwrite?"):
            continue
        base_url = click.prompt("Base URL", default="https://fapi.asterdex.com")
        description = click.prompt("Account description (optional)", default="")
        try:
            if auth_choice == "v3":
                user = click.prompt("User (main account wallet address)")
                signer = click.prompt("Signer (API wallet address)")
                private_key = click.prompt("Private Key (signer private key)", hide_input=True)
                if account_id in cm._config["accounts"]:
                    if cm._config["accounts"][account_id].get("auth_type") == "eip712":
                        cm.update_account_v3(account_id, user=user, signer=signer, private_key=private_key,
                                            base_url=base_url, description=description)
                    else:
                        cm.remove_account(account_id)
                        cm.add_account_v3(account_id, user, signer, private_key, base_url=base_url, description=description)
                else:
                    cm.add_account_v3(account_id, user, signer, private_key, base_url=base_url, description=description)
                click.echo(f"✓ V3 account {account_id} configured")
            else:
                api_key = click.prompt("API Key")
                api_secret = click.prompt("API Secret", hide_input=True)
                if account_id in cm._config["accounts"]:
                    if cm._config["accounts"][account_id].get("auth_type") == "eip712":
                        cm.remove_account(account_id)
                        cm.add_account(account_id, api_key, api_secret, base_url=base_url, description=description)
                    else:
                        cm.update_account(account_id, api_key=api_key, api_secret=api_secret, base_url=base_url, description=description)
                else:
                    cm.add_account(account_id, api_key, api_secret, base_url=base_url, description=description)
                click.echo(f"✓ Account {account_id} configured")
        except Exception as e:
            click.echo(f"✗ Failed: {e}")
            continue
        if not click.confirm("Add another account?", default=False):
            break
    click.echo(f"\nConfiguration saved: {cm.get_config_path()}")


@cli.command()
@click.option("--port", default=9002, help="Service port", type=int)
@click.option("--host", default="127.0.0.1", help="Service host")
@click.option("--daemon", "-d", is_flag=True, help="Run in the background")
def start(port: int, host: str, daemon: bool) -> None:
    """Start the MCP service"""
    try:
        if _is_server_running(port):
            click.echo(f"MCP service already running on port {port}")
            return
        cm = ConfigManager()
        accounts = cm.list_accounts()
        if not accounts:
            click.echo("No accounts configured. Run first: aster-mcp config", err=True)
            sys.exit(1)
        click.echo(f"Starting Aster MCP service... {host}:{port}")
        if daemon:
            _start_daemon(host, port)
        else:
            server = SimpleAsterMCPServer(port=port, host=host)
            try:
                signal.signal(signal.SIGINT, lambda s, f: sys.exit(0))
                signal.signal(signal.SIGTERM, lambda s, f: sys.exit(0))
            except ValueError:
                pass
            server.run(transport="sse")
    except Exception as e:
        click.echo(f"Failed to start: {e}", err=True)
        sys.exit(1)


@cli.command()
@click.option("--port", default=9002, type=int)
def stop(port: int) -> None:
    """Stop the MCP service"""
    pid_file = Path.home() / ".config" / "aster-mcp" / f"mcp_{port}.pid"
    if not pid_file.exists():
        click.echo(f"No MCP service running on port {port}")
        return
    try:
        with open(pid_file) as f:
            pid = int(f.read().strip())
    except (IOError, ValueError):
        click.echo("Invalid PID file")
        pid_file.unlink(missing_ok=True)
        return
    try:
        os.kill(pid, signal.SIGTERM)
        for _ in range(10):
            try:
                os.kill(pid, 0)
                time.sleep(0.5)
            except ProcessLookupError:
                break
        else:
            os.kill(pid, signal.SIGKILL)
        pid_file.unlink(missing_ok=True)
        click.echo("MCP service stopped")
    except ProcessLookupError:
        pid_file.unlink(missing_ok=True)
        click.echo("Process already exited; cleaned up PID file")
    except Exception as e:
        click.echo(f"Failed to stop: {e}", err=True)
        sys.exit(1)


@cli.command()
@click.option("--port", default=9002, type=int)
@click.option("--json-output", is_flag=True)
def status(port: int, json_output: bool) -> None:
    """Show service status"""
    try:
        cm = ConfigManager()
        info = {
            "service": "aster-mcp",
            "version": __version__,
            "port": port,
            "running": _is_server_running(port),
            "config_path": cm.get_config_path(),
            "accounts": {aid: {"description": a.get("description", ""), "valid": cm.validate_account(aid)} for aid, a in cm.list_accounts().items()},
        }
        if json_output:
            click.echo(json.dumps(info, indent=2, ensure_ascii=False))
        else:
            click.echo("=== Aster MCP service status ===")
            click.echo(f"Version: {info['version']}")
            click.echo(f"Port: {info['port']}")
            click.echo(f"Status: {'running' if info['running'] else 'stopped'}")
            click.echo(f"Config: {info['config_path']}")
            for aid, a in info["accounts"].items():
                click.echo(f"  {'✓' if a['valid'] else '✗'} {aid} - {a['description']}")
    except Exception as e:
        click.echo(f"Failed to read status: {e}", err=True)
        sys.exit(1)


@cli.command()
@click.option("--json-output", is_flag=True)
def list(json_output: bool) -> None:
    """List configured accounts"""
    try:
        cm = ConfigManager()
        accounts = cm.list_accounts()
        if not accounts:
            click.echo("No accounts configured. Add one with: aster-mcp config")
            return
        if json_output:
            click.echo(json.dumps(accounts, indent=2, ensure_ascii=False))
        else:
            for aid, a in accounts.items():
                auth = a.get("auth_type", "hmac")
                click.echo(f"  • {aid}  [{auth}]  {a.get('description', '')}  ({a.get('base_url', '')})")
    except Exception as e:
        click.echo(f"Failed to list: {e}", err=True)
        sys.exit(1)


@cli.command()
@click.argument("account_id")
def test(account_id: str) -> None:
    """Test the account connection"""
    _test_connection(account_id)


def _test_connection(account_id: str) -> None:
    try:
        cm = ConfigManager()
        acc = cm.get_account(account_id)
        base = acc.get("base_url", "https://fapi.asterdex.com")
        if acc.get("auth_type") == "eip712":
            c = AsterClientV3(acc["user"], acc["signer"], acc["private_key"], base)
        else:
            c = AsterClient(acc["api_key"], acc["api_secret"], base)
        t = c.get_server_time()
        click.echo("✓ Connection successful")
        click.echo(f"  Server time: {t}")
    except Exception as e:
        click.echo(f"✗ Connection failed: {e}", err=True)
        sys.exit(1)


@cli.command()
@click.option("--backup-path", help="Backup file path")
def backup(backup_path: Optional[str]) -> None:
    """Back up the configuration file (excludes the .key file)"""
    try:
        cm = ConfigManager()
        path = cm.backup_config(backup_path)
        click.echo(f"Configuration backed up to: {path}")
    except Exception as e:
        click.echo(f"Backup failed: {e}", err=True)
        sys.exit(1)


def _is_server_running(port: int) -> bool:
    import socket
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        result = sock.connect_ex(("127.0.0.1", port))
        sock.close()
        return result == 0
    except Exception:
        return False


def _start_daemon(host: str, port: int) -> None:
    import subprocess
    pid_dir = Path.home() / ".config" / "aster-mcp"
    pid_dir.mkdir(parents=True, exist_ok=True)
    pid_file = pid_dir / f"mcp_{port}.pid"
    cmd = [sys.executable, "-m", "aster_mcp.cli", "start", "--host", host, "--port", str(port)]
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    pid_file.write_text(str(proc.pid))
    time.sleep(2)
    if _is_server_running(port):
        click.echo(f"MCP service started in background (PID: {proc.pid})")
    else:
        click.echo("Service failed to start", err=True)
        pid_file.unlink(missing_ok=True)
        sys.exit(1)


if __name__ == "__main__":
    cli()
