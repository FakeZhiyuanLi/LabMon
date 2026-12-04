# Security

LabMon serves a dashboard on your tailnet, runs collectors on your machines
and can notify you, so security reports are welcome.

**Please report a vulnerability privately**, with GitHub's "Report a
vulnerability" button on this repository (Security tab), not in a public
issue. Include what you found, how to reproduce it and the version
(`labmon --version`). If you cannot use that button, open an issue that says
only that you have a security report, with no details, and wait for a private
way to send it.

The Glances collector that LabMon installs on Tailscale nodes is pinned in
`agent/glances-requirements.txt`. A vulnerability in one of those pinned
versions is a LabMon issue too: report it the same way.

How LabMon is meant to be safe (tailnet-only binding, roles from
`tailscale whois`, proposals that only the hub applies, read-only node
readers, pinned SSH host keys and forced-command keys) is described in the
README's [security model](README.md#security-model).
