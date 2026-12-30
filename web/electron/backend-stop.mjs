// A successful kill() means the signal was delivered. Only exit confirms shutdown.
export function stopBackend(child, graceMs) {
  if (!child?.pid || child.exitCode !== null || child.signalCode !== null) {
    return Promise.resolve();
  }
  return new Promise((resolve) => {
    let timer;
    function finish() {
      clearTimeout(timer);
      child.off("exit", finish);
      resolve();
    }
    child.once("exit", finish);
    timer = setTimeout(() => {
      // Keep quit bounded even if the OS cannot reap this process promptly.
      timer = setTimeout(finish, graceMs);
      child.kill("SIGKILL");
    }, graceMs);
    child.kill("SIGTERM");
  });
}
