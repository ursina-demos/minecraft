const frame = document.querySelector("#game");
const panel = document.querySelector("#panel");
const message = document.querySelector("#message");
const actions = document.querySelector("#actions");
const notice = document.querySelector("#notice");
const flightTest = document.documentElement.dataset.mode === "elytra-test";
const flightTools = document.querySelector("#flight-tools");
const gameResources = new URL(".", import.meta.url);
const timeout = AbortSignal.timeout(180_000);
// The full game is installed into MEMFS. Panda's optional HTTP mount also
// probes missing model variants at the origin root, outside this Pages site.
const entry = `# Ursina( is constructed by the imported game.
from panda3d.core import Filename, VirtualFileSystem, VirtualFileMountSystem
vfs = VirtualFileSystem.get_global_ptr()
for mount in tuple(vfs.get_mounts()):
    if mount.get_type().get_name() == "VirtualFileMountHTTP":
        vfs.unmount(mount)
vfs.mount(VirtualFileMountSystem(Filename("/")), Filename("/"), 0)
${flightTest ? 'import os\nos.environ["VOXEL_ELYTRA_TEST"] = "1"\n' : ""}import ios_bootstrap
ios_bootstrap.start()
`;

document.querySelector("#retry").addEventListener("click", () => location.reload());
if (flightTest) {
  document.querySelector("#restart-flight").addEventListener("click", () => location.reload());
  document.querySelector("#flight-help").addEventListener("toggle", event => {
    if (!event.currentTarget.open) frame.contentDocument?.getElementById("canvas")?.focus();
  });
}

function warnStorage() {
  notice.textContent = "Your browser cannot save this world right now.";
  notice.hidden = false;
}

function openDatabase() {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open("voxel-world:" + location.pathname.replace(/index\.html$/, ""), 1);
    request.onupgradeneeded = () => request.result.createObjectStore("world");
    request.onerror = () => reject(request.error);
    request.onblocked = () => reject(new Error("Your saved world is open in another tab."));
    request.onsuccess = () => resolve(request.result);
  });
}

async function setupSaves(runtime) {
  if (flightTest) {
    // The flight deck always starts fresh inside this frame's own MEMFS.
    runtime.__voxelNativeSavedFiles = [];
    runtime.voxelIOSSaveFiles = () => {};
    return;
  }
  try {
    const db = await openDatabase();
    const records = await new Promise((resolve, reject) => {
      const request = db.transaction("world").objectStore("world").get("files");
      request.onsuccess = () => resolve(request.result || []);
      request.onerror = () => reject(request.error);
    });
    runtime.__voxelNativeSavedFiles = records;
    runtime.voxelIOSSaveFiles = raw => {
      try {
        const snapshot = JSON.parse(raw);
        if (snapshot.version !== 1 || !Array.isArray(snapshot.files)) return;
        const transaction = db.transaction("world", "readwrite");
        transaction.onabort = warnStorage;
        transaction.objectStore("world").put(snapshot.files, "files");
      } catch {
        warnStorage();
      }
    };
    document.addEventListener("visibilitychange", () => {
      if (document.hidden) runtime.voxelIOSQueueAction?.("__voxel_save__");
    });
  } catch {
    warnStorage();
  }
}

async function resource(name) {
  const response = await fetch(new URL("payload/" + name, gameResources), { signal: timeout });
  if (!response.ok) throw new Error("Failed to load game file " + name);
  return response.blob();
}

function asAsset(path, blob) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(reader.error);
    reader.onload = () => resolve({ path, size: blob.size, data: reader.result.split(",")[1] });
    reader.readAsDataURL(blob);
  });
}

async function loadPayload() {
  const listing = await resource("payload_manifest.json");
  const manifest = JSON.parse(await listing.text());
  if (!Array.isArray(manifest.archives) || !manifest.archives.length ||
      !manifest.archives.every(path => /^game-\d+\.part$/.test(path))) {
    throw new Error("The game file list is invalid.");
  }
  const files = [
    await asAsset("ios_bootstrap.py", await resource("ios_bootstrap.py")),
    await asAsset("__voxel_archives/payload_manifest.json", listing)
  ];
  for (const [i, path] of manifest.archives.entries()) {
    message.textContent = "Loading game data… " + (i + 1) + "/" + manifest.archives.length;
    files.push(await asAsset("__voxel_archives/" + path, await resource(path)));
  }
  return { sourcePath: "main.py", files };
}

function loadRuntime() {
  return new Promise((resolve, reject) => {
    frame.addEventListener("load", () => {
      const runtime = frame.contentWindow;
      if (typeof runtime.runCodeAfterNativeReload !== "function") {
        reject(new Error("The game engine failed to load."));
        return;
      }
      const style = runtime.document.createElement("style");
      style.setAttribute("nonce", "ursina-runtime");
      style.textContent = "#status,#runtime-console-panel,#stop-button{display:none!important}";
      if (flightTest) style.textContent += '[data-voxel-action="__voxel_save__"]{display:none!important}';
      runtime.document.head.append(style);
      const controls = runtime.document.createElement("script");
      controls.src = new URL("controls.js", gameResources).href;
      controls.onload = () => resolve(runtime);
      controls.onerror = () => reject(new Error("The game controls failed to load."));
      runtime.document.head.append(controls);
    }, { once: true });
    frame.src = new URL("runtime/scene_viewer.html", gameResources).href;
  });
}

async function start() {
  const [runtime, assets] = await Promise.all([loadRuntime(), loadPayload()]);
  await setupSaves(runtime);
  message.textContent = "Building the world…";
  const deadline = Date.now() + 180_000;
  // The WASM runner marks itself ready inside Emscripten's postRun callback.
  // Start from a later task so Panda3D and the Python compatibility shims are installed.
  while (!runtime.__nativeUrsinaRunner?.ready) {
    if (runtime.__ursinaRuntimeFatal) throw new Error("The game engine failed to load.");
    if (Date.now() >= deadline) throw new Error("The game engine took too long to start.");
    await new Promise(resolve => setTimeout(resolve, 20));
  }
  await new Promise(resolve => setTimeout(resolve, 0));
  runtime.runCodeAfterNativeReload(1, entry, assets);
  while (Date.now() < deadline) {
    const state = runtime.getNativeRunState(1);
    if (runtime.__ursinaRuntimeFatal || state?.state === "failed") {
      throw new Error("The game could not start.");
    }
    const lines = runtime.__nativeUrsinaRunner.consoleLines;
    const latest = lines.findLast(line => line.includes("[Voxel iOS stream] {"));
    if (latest) {
      const world = JSON.parse(latest.slice(latest.indexOf("{")));
      if (world.ready && world.triangles > 0) {
        panel.hidden = true;
        if (flightTools) flightTools.hidden = false;
        runtime.document.getElementById("canvas").focus();
        return;
      }
    }
    await new Promise(resolve => setTimeout(resolve, 200));
  }
  throw new Error("The world took too long to start.");
}

start().catch(error => {
  message.textContent = error.message || "The game could not start.";
  actions.hidden = false;
});
