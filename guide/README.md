# LabMon guide

The user guide at <https://docs.labmon.betanine.dev/>, built with
[Astro Starlight](https://starlight.astro.build). It is a static site.

## Where the pages come from

- Hand-written pages: `src/content/docs/` (`start/`, `dashboard/`,
  `reference/configuration.md`, `reference/security.md`,
  `reference/architecture.md`, `index.mdx`).
- Generated pages (git-ignored): `npm run sync` (run before every `dev` and
  `build`) copies `../docs/agent-guide.md`, `../docs/providers.md` and
  `../docs/operations.md` into the guide, builds `reference/widgets.md` from
  `../scripts/dashboard_spec.py` and `reference/commands.md` from
  `labmon --help`. Edit the sources, not the copies.

When a README section changes (install, nodes, services, security model),
update the matching hand-written page too.

## Screenshots

The pictures in `src/assets/screens/`, and the website's `../site/screenshot.jpg`
and `../site/breakdown.jpg` (which the README shows too), come from
`labmon demo` (made-up nodes, projects and agents). After a change to what a
page looks like, take them again with `scripts/screenshots.mjs`; it needs
Node 22+ and a Chrome started with remote debugging (the script's header has
the commands), and takes all of them, or only the ones you name. Start the
demo about five minutes earlier, so its alerts are firing rather than
waiting. Look at each before committing: the demo's clock and numbers move,
so a shot can catch something odd.

## Work on it

Needs Node 18.20.8+ (Node 24 on ms1) and Python 3.9+.

```sh
cd guide
npm ci
npm run dev -- --host 127.0.0.1     # http://127.0.0.1:4321/
npm run build                       # static site in dist/, with search
```

## Publish

`scripts/build-release.sh` builds a committed revision from `git archive`,
so uncommitted work is never published, and writes the static site as a
tarball:

```sh
guide/scripts/build-release.sh            # HEAD
guide/scripts/build-release.sh b1d671b    # a given commit
# -> ~/.cache/labmon-guide/labmon-guide-<rev>.tar.gz
```

Unpack it into a new release folder on the web server and switch a
`current` symlink to it, so the previous release stays ready for a rollback.
Serve it with a Content-Security-Policy that allows the site's own scripts and
search (`script-src 'self' 'wasm-unsafe-eval'` plus the hashes Astro adds to
each page).
