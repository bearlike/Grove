# packaging

How Grove is installed and run as a service. CI component: **tooling**.

```
packaging/
├── systemd/          the `make systemd` reference (see systemd/README.md)
├── docker/           clean-install smoke test in a fresh container
└── otel-collector/   OpenTelemetry collector config (see otel-collector/README.md)
```

`grove setup` and `grove service install` run the daemon and dashboard under
launchd on macOS or systemd on Linux. Their unit templates ship in the package,
at `src/grove/core/data/services/`, and `tools/reinstall.sh` restarts either.

Install paths, the locked-versus-unlocked dependency trap and the service
contract are in [CLAUDE.md](CLAUDE.md). The unlocked install is checked daily by
`.github/workflows/nightly.yml`.
