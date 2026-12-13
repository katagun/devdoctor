/**
 * Playwright's web server: build the hermetic fixture, then run `devdoctor serve`
 * under it. Runs as a child of Playwright, which stops it when the run ends.
 */
import { spawn } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { PORT, buildFixture, envFile } from "./fixture";

const repoRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../..");
const env = buildFixture();

// Providers that shell out (ollama, docker, xcrun, ...) probe PATH, so the
// server sees a PATH holding only the system tools the memory page reads,
// plus `rm`: a cleanup's delete-path actions run it for real, against paths
// under this fixture home. Pass only the fixture variables so provider
// overrides from the developer's environment cannot point to live caches.
const bin = path.join(env.DEVDOCTOR_E2E_ROOT, "bin");
fs.mkdirSync(bin);
for (const tool of ["ps", "sysctl", "vm_stat", "rm"]) {
  const found = Bun.which(tool);
  if (found !== null) fs.symlinkSync(found, path.join(bin, tool));
}
// The Disk prune test creates this store only for the duration of its run.
fs.writeFileSync(path.join(bin, "pnpm"), `#!/bin/sh
case "$1 $2" in
  "store path") printf '%s\\n' "$HOME/pnpm-store" ;;
  "store prune") rm -f "$HOME/pnpm-store/prunable.bin" ;;
  *) exit 1 ;;
esac
`, { mode: 0o755 });
// With no `docker` on PATH the docker provider falls back to Docker Desktop's CLI
// at a fixed path, which reaches a real daemon; the empty value turns that off.
const serverEnv: NodeJS.ProcessEnv = {
  ...env,
  PATH: bin,
  TMPDIR: env.DEVDOCTOR_E2E_ROOT,
  DEVDOCTOR_DOCKER_BUNDLED_CLI: "",
};

// The venv's entry point rather than `uv run`: under the fixture HOME, uv would
// look for its cache and managed interpreters in the wrong place.
const devdoctor = path.join(repoRoot, ".venv", "bin", "devdoctor");
if (!fs.existsSync(devdoctor)) {
  throw new Error(`${devdoctor} is missing; run \`uv sync --extra web\` first`);
}

const server = spawn(devdoctor, ["serve", "--port", String(PORT), "--no-browser"], {
  cwd: repoRoot,
  env: serverEnv,
  stdio: "inherit",
});

function cleanup(): void {
  if (server.exitCode === null) server.kill("SIGTERM");
  fs.rmSync(env.DEVDOCTOR_E2E_ROOT, { recursive: true, force: true });
  fs.rmSync(envFile(), { force: true });
}
for (const signal of ["SIGINT", "SIGTERM"] as const) {
  process.on(signal, () => {
    cleanup();
    process.exit(0);
  });
}
server.on("exit", (code) => {
  cleanup();
  process.exit(code ?? 1);
});
