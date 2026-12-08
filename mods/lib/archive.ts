// Archive extraction with the external 7z binary (zip, 7z, rar). No shell: arguments go through spawn.
import { spawn } from "node:child_process";
import { lstat, mkdir, readdir, rm } from "node:fs/promises";
import { join, relative, resolve } from "node:path";

/** Extract `archive` into a fresh `dest`. Any failure, or a symlink in the result, leaves no `dest` behind. */
export async function extractArchive(archive: string, dest: string): Promise<void> {
  await checkListing(archive);
  await rm(dest, { recursive: true, force: true });
  await mkdir(dest, { recursive: true });
  try {
    await run7z(["x", "-y", `-o${resolve(dest)}`, resolve(archive)]);
    await refuseLinks(dest, dest);
  } catch (err) {
    await rm(dest, { recursive: true, force: true });
    throw err;
  }
}

/** Refuse before extraction: symlink entries, absolute paths, `..` segments (from `7z l -slt`). */
async function checkListing(archive: string): Promise<void> {
  const out = await run7z(["l", "-slt", resolve(archive)]);
  const body = out.split(/\n-{5,}\n/).slice(1).join("\n"); // entries follow the dashed line
  let path = "";
  for (const line of body.split("\n")) {
    if (line.startsWith("Path = ")) {
      path = line.slice(7).replace(/\\/g, "/");
      if (path.startsWith("/") || /^[A-Za-z]:/.test(path) || path.split("/").includes("..")) {
        throw new Error(`archive entry escapes the extraction dir: ${path}`);
      }
    } else if (line.startsWith("Attributes = ") && /(^|\s)l[rwx-]{9}/.test(line.slice(13))) {
      throw new Error(`archive contains a symlink: ${path}`);
    }
  }
}

function run7z(args: string[]): Promise<string> {
  return new Promise((done, fail) => {
    const child = spawn("7z", args, { stdio: ["ignore", "pipe", "pipe"] });
    let stdout = "";
    let stderr = "";
    child.stdout.on("data", (chunk) => (stdout += chunk));
    child.stderr.on("data", (chunk) => (stderr += chunk));
    child.on("error", fail);
    child.on("close", (code) =>
      code === 0 ? done(stdout) : fail(new Error(`7z exited with ${code}: ${stderr.trim()}`)),
    );
  });
}

async function refuseLinks(root: string, dir: string): Promise<void> {
  for (const name of await readdir(dir)) {
    const path = join(dir, name);
    const st = await lstat(path);
    if (st.isSymbolicLink()) throw new Error(`archive contains a symlink: ${relative(root, path)}`);
    if (st.isDirectory()) await refuseLinks(root, path);
  }
}
