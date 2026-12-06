"""Command line: twindesk run | parrot | init | on | off | toggle | status | state | clear | quit | key"""
from __future__ import annotations

import argparse
import os
import signal
import socket
import sys

from . import __version__
from . import config as C


def _load(args) -> C.Config:
    return C.load(args.config)


def cmd_init(args) -> int:
    path = args.config or C.default_config_path()
    if os.path.exists(path) and not args.force:
        print(f"Config already exists: {path}\nUse --force to overwrite it.")
        return 1
    key = C.generate_key() if not args.key else args.key
    try:
        normalized = C.normalize_key(key)
    except C.ConfigError as e:
        print(f"Error: {e}")
        return 1
    key = "-".join(normalized[i:i + 5] for i in range(0, 20, 5))
    cfg = C.Config(key=key, name=args.name or socket.gethostname(), peer_side=args.peer_side)
    if args.listen is not None:
        cfg.listen = args.listen
    else:
        cfg.connect = args.connect
    cfg.validate()
    C.save(cfg, path)
    print(f"Wrote {path}")
    if not args.key:
        print("\nPairing key (enter this on the other machine):\n")
        print(f"    {key}\n")
    return 0


def cmd_key(args) -> int:
    print(_load(args).key)
    return 0


def cmd_control(args) -> int:
    from .control import send_command
    try:
        port = _load(args).control_port
    except C.ConfigError:
        port = C.DEFAULT_CONTROL_PORT
    try:
        print(send_command(port, args.cmd))
        return 0
    except OSError:
        print("TwinDesk is not running.")
        return 1


def cmd_run(args) -> int:
    cfg = _load(args)
    from .log import log, setup
    setup(os.path.dirname(cfg.path), args.verbose)
    log.info("TwinDesk %s starting on %s as '%s' (%s, peer is %s)", __version__, sys.platform, cfg.name,
             f"listening on {cfg.listen}" if cfg.listen else f"connecting to {cfg.connect}", cfg.peer_side)

    from .control import ControlServer
    from .core import Core
    from .net import Link
    from .platforms import make_platform

    try:
        control = ControlServer(cfg.control_port)
    except OSError:
        log.error("TwinDesk is already running (control port %d is in use).", cfg.control_port)
        return 1

    platform = make_platform(cfg)
    core = Core(cfg, platform)
    link = Link(cfg, C.psk_from_key(cfg.key), core.make_hello, core.post, core.inbox.handle)
    core.link = link
    control.start(core)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, lambda *_: core.post(("quit",)))
    try:
        platform.start(core)
        link.start()
        core.run()
    except KeyboardInterrupt:
        pass
    except Exception:  # noqa: BLE001
        log.exception("Fatal error")
        return 1
    finally:
        core.shutdown()
        platform.stop()
        control.close()
        log.info("TwinDesk stopped")
    return 0


def cmd_parrot(args) -> int:
    if sys.platform == "win32":
        from .parrot.app_tk import main as parrot_main
    else:
        from .parrot.app_gtk import main as parrot_main
    return parrot_main(args.config)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="twindesk", description="Share one mouse, the clipboard and files between two computers.")
    ap.add_argument("--config", help=f"config file (default: {C.default_config_path()})")
    ap.add_argument("--version", action="version", version=f"twindesk {__version__}")
    sub = ap.add_subparsers(dest="command")

    r = sub.add_parser("run", help="run the agent")
    r.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    r.set_defaults(func=cmd_run)

    i = sub.add_parser("init", help="write a config file")
    g = i.add_mutually_exclusive_group(required=True)
    g.add_argument("--listen", nargs="?", const=f"0.0.0.0:{C.DEFAULT_PORT}", metavar="ADDR",
                   help="wait for the other machine (default 0.0.0.0:24800)")
    g.add_argument("--connect", metavar="HOST", help="'auto' to find the other machine on the LAN, or its IP")
    i.add_argument("--peer-side", required=True, choices=C.SIDES, help="where the other screen is, seen from here")
    i.add_argument("--key", help="pairing key from the other machine (omit to generate a new one)")
    i.add_argument("--name", help="name shown on the other machine")
    i.add_argument("--force", action="store_true", help="overwrite an existing config")
    i.set_defaults(func=cmd_init)

    for c, h in (("on", "turn sharing on"), ("off", "turn sharing off"), ("toggle", "switch on/off"),
                 ("status", "show state"), ("quit", "stop the agent")):
        p = sub.add_parser(c, help=h)
        p.set_defaults(func=cmd_control, cmd=c)
    pr = sub.add_parser("parrot", help="show the parrot (on/off switch, status and clipboard)")
    pr.set_defaults(func=cmd_parrot)
    for c, h in (("state", "print the full state as JSON"), ("clear", "clear the clipboard history")):
        p = sub.add_parser(c, help=h)
        p.set_defaults(func=cmd_control, cmd=c)
    k = sub.add_parser("key", help="print the pairing key")
    k.set_defaults(func=cmd_key)

    args = ap.parse_args(argv)
    if not getattr(args, "func", None):
        ap.print_help()
        return 1
    try:
        return args.func(args)
    except C.ConfigError as e:
        print(f"Config error: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
