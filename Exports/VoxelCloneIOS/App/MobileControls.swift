import Foundation

/// Touch and hardware keyboard controls for the standalone player. Inject at document start in the
/// page content world so the existing runtime's FS is available to this script.
enum MobileControls {
    static let script = #"""
    (function () {
        "use strict";
        if (window.__voxelIOSControlsInstalled) return;
        window.__voxelIOSControlsInstalled = true;

        const inputPath = "/src/__voxel_mobile_input.json";
        const activeTouches = new Map();
        const keyOwners = new Map();
        const keyboardKeys = new Map();
        const state = {
            version: 1, sequence: 0, moveX: 0, moveY: 0,
            lookX: 0, lookY: 0, held: [], actions: [],
            pointer: {x: 0.5, y: 0.5, active: false}
        };
        let nextActionID = 1;
        let dirty = true;
        let lastWriteTime = 0;
        let root = null;
        let stick = null;
        let joystick = null;
        let joystickOwner = null;
        let lookOwner = null;
        let canvasPointerOwner = null;
        let inventoryOpen = false;
        let paused = false;
        let selectedSlot = "1";
        let lastKeyboardLookTime = null;

        function runtimeFilesystem() {
            try {
                if (typeof FS !== "undefined" && FS && typeof FS.writeFile === "function") return FS;
                if (window.Module && window.Module.FS && typeof window.Module.FS.writeFile === "function") return window.Module.FS;
                if (window.FS && typeof window.FS.writeFile === "function") return window.FS;
            } catch (_) {}
            return null;
        }

        function flush(force) {
            const now = performance.now();
            if (!force && !dirty && now - lastWriteTime < 250) return;
            const filesystem = runtimeFilesystem();
            if (!filesystem) return;
            try {
                if (typeof filesystem.mkdirTree === "function") filesystem.mkdirTree("/src");
                state.held = Array.from(keyOwners.keys()).sort();
                const nextSequence = state.sequence + 1;
                filesystem.writeFile(inputPath, JSON.stringify(Object.assign({}, state, {sequence: nextSequence})), {encoding: "utf8"});
                state.sequence = nextSequence;
                lastWriteTime = now;
                dirty = false;
            } catch (_) {
                // FS exists before the runtime is ready. The animation/heartbeat
                // loop retries without calling into the Python interpreter.
                dirty = true;
            }
        }

        function changed() { dirty = true; }

        function action(key) {
            const edge = {id: nextActionID++, key: key};
            if (/^(left|right) mouse (down|up)$/.test(key) && state.pointer.active) {
                // Preserve the position of each edge even if several taps reach
                // Python in one frame and the top-level pointer has moved on.
                edge.pointer = Object.assign({}, state.pointer);
            }
            state.actions.push(edge);
            // Retain recent edges across Python frames; the consumer tracks ids.
            if (state.actions.length > 512) state.actions.splice(0, state.actions.length - 512);
            changed();
        }

        // Native lifecycle saves join the same queue as touch actions so Python
        // never receives overlapping calls while its WASM frame is running.
        window.voxelIOSQueueAction = function (key) {
            if (typeof key !== "string" || !key || key.length > 64) return false;
            action(key);
            flush(true);
            return true;
        };

        function hold(key, owner) {
            let owners = keyOwners.get(key);
            if (!owners) {
                owners = new Set();
                keyOwners.set(key, owners);
                action(key === "left mouse" || key === "right mouse" ? key + " down" : key);
            }
            owners.add(owner);
            changed();
        }

        function release(key, owner) {
            const owners = keyOwners.get(key);
            if (!owners) return;
            owners.delete(owner);
            if (owners.size) return;
            keyOwners.delete(key);
            if (key === "left mouse" || key === "right mouse") action(key + " up");
            changed();
        }

        function moveStick(x, y) {
            if (!joystick || !stick) return;
            const rect = joystick.getBoundingClientRect();
            const radius = Math.max(1, rect.width * 0.32);
            const dx = x - (rect.left + rect.width / 2);
            const dy = y - (rect.top + rect.height / 2);
            const distance = Math.hypot(dx, dy);
            const scale = distance > radius ? radius / distance : 1;
            const nx = dx * scale / radius;
            const ny = dy * scale / radius;
            // Remap a small dead zone while retaining analog speed and direction.
            const magnitude = Math.min(1, distance / radius);
            const strength = magnitude <= 0.12 ? 0 : (magnitude - 0.12) / 0.88;
            const normalized = Math.hypot(nx, ny) || 1;
            state.moveX = nx / normalized * strength;
            state.moveY = -ny / normalized * strength;
            stick.style.transform = "translate(" + (nx * radius) + "px," + (ny * radius) + "px)";
            changed();
        }

        function centerStick() {
            state.moveX = 0;
            state.moveY = 0;
            if (stick) stick.style.transform = "translate(0px,0px)";
            changed();
        }

        function buttonActive(element, active) {
            if (!element) return;
            element.classList.toggle("is-held", active);
            if (element.dataset.voxelHeld) element.setAttribute("aria-pressed", active ? "true" : "false");
        }

        function releaseTouch(identifier) {
            const touch = activeTouches.get(identifier);
            if (!touch) return;
            activeTouches.delete(identifier);
            if (touch.role === "move") {
                joystickOwner = null;
                centerStick();
            } else if (touch.role === "look") {
                lookOwner = null;
            } else if (touch.role === "canvas-ui") {
                release("left mouse", identifier);
                canvasPointerOwner = null;
            } else if (touch.key) {
                release(touch.key, identifier);
                buttonActive(touch.element, Array.from(activeTouches.values()).some(function (other) {
                    return other.element === touch.element;
                }));
            } else {
                buttonActive(touch.element, false);
            }
        }

        function releaseAll() {
            Array.from(activeTouches.keys()).forEach(releaseTouch);
            // Include any accessibility pulse that is still pending.
            Array.from(keyOwners.keys()).forEach(function (key) {
                Array.from(keyOwners.get(key)).forEach(function (owner) { release(key, owner); });
            });
            keyboardKeys.clear();
            lastKeyboardLookTime = null;
            joystickOwner = null;
            lookOwner = null;
            canvasPointerOwner = null;
            centerStick();
            if (root) root.querySelectorAll(".is-held").forEach(function (button) { buttonActive(button, false); });
            flush(true);
        }

        function renderUIState() {
            if (!root) return;
            root.classList.toggle("is-ui-open", inventoryOpen || paused);
            if (!inventoryOpen && !paused && state.pointer.active) {
                state.pointer.active = false;
                changed();
            }
            const inventoryButton = root.querySelector('[data-voxel-action="e"]');
            const pauseButton = root.querySelector('[data-voxel-action="escape"]');
            inventoryButton.textContent = inventoryOpen ? "Close bag" : "Inventory";
            inventoryButton.setAttribute("aria-pressed", inventoryOpen ? "true" : "false");
            pauseButton.textContent = paused ? "Resume" : "Pause";
            pauseButton.setAttribute("aria-pressed", paused ? "true" : "false");
        }

        function renderSelectedSlot() {
            if (!root) return;
            root.querySelectorAll(".voxel-slot").forEach(function (button) {
                const selected = button.dataset.voxelAction === selectedSlot;
                button.classList.toggle("is-selected", selected);
                button.setAttribute("aria-pressed", selected ? "true" : "false");
            });
        }

        // The Python adapter may call this hook when a canvas menu changes state.
        // It keeps the look surface away from inventory and pause-menu hit targets.
        window.voxelIOSSetUIState = function (value) {
            if (!value || typeof value !== "object") return;
            const nextInventory = typeof value.inventoryOpen === "boolean" ? value.inventoryOpen : inventoryOpen;
            const nextPaused = typeof value.paused === "boolean" ? value.paused : paused;
            if (nextInventory !== inventoryOpen || nextPaused !== paused) releaseAll();
            inventoryOpen = nextInventory;
            paused = nextPaused;
            if (typeof value.selectedSlot === "string" && /^[1-9]$/.test(value.selectedSlot)) {
                selectedSlot = value.selectedSlot;
                renderSelectedSlot();
            }
            renderUIState();
        };

        function tapAction(key) {
            if (key === "e") {
                releaseAll();
                inventoryOpen = !inventoryOpen;
                renderUIState();
            } else if (key === "escape") {
                releaseAll();
                if (inventoryOpen) {
                    inventoryOpen = false;
                    key = "e";
                }
                else paused = !paused;
                renderUIState();
            } else if (/^[1-9]$/.test(key)) {
                selectedSlot = key;
                renderSelectedSlot();
            }
            action(key);
        }

        function controlFor(target) {
            return target && typeof target.closest === "function" ? target.closest("[data-voxel-role]") : null;
        }

        function canvasFor(target) {
            const canvas = document.getElementById("canvas");
            if (!canvas || !target) return null;
            return target === canvas || canvas.contains(target) || target.id === "canvasHost" ? canvas : null;
        }

        function updateCanvasPointer(canvas, x, y) {
            const rect = canvas.getBoundingClientRect();
            if (!(rect.width > 0 && rect.height > 0)) return false;
            state.pointer = {
                x: Math.max(0, Math.min(1, (x - rect.left) / rect.width)),
                y: Math.max(0, Math.min(1, (y - rect.top) / rect.height)),
                active: true
            };
            changed();
            return true;
        }

        function focusGameplay(target) {
            if (inventoryOpen || paused || editableTarget(target) || editableTarget(document.activeElement)) return;
            const canvas = document.getElementById("canvas");
            if (!canvas) return;
            // Overlay events are consumed before the generic canvas handler can
            // focus it. Keep both the DOM and the native WK responder in sync.
            if (document.activeElement !== canvas) {
                try { canvas.focus({preventScroll: true}); } catch (_) { canvas.focus(); }
            }
            try {
                const bridge = window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.voxelFocus;
                if (bridge) bridge.postMessage(null);
            } catch (_) {}
        }

        function begin(identifier, target, x, y) {
            const element = controlFor(target);
            if (!root) return false;
            if (!element || !root.contains(element)) {
                const canvas = canvasFor(target);
                if (!canvas) return false;
                const rect = canvas.getBoundingClientRect();
                if (x < rect.left || x > rect.left + rect.width || y < rect.top || y > rect.top + rect.height) return false;
                if (inventoryOpen || paused) {
                    if (canvasPointerOwner !== null) return true;
                    if (!updateCanvasPointer(canvas, x, y)) return false;
                    canvasPointerOwner = identifier;
                    activeTouches.set(identifier, {role: "canvas-ui", element: canvas});
                    hold("left mouse", identifier);
                    return true;
                }
                // Also accept a right-side canvas drag when the browser targets
                // the canvas directly rather than the transparent look surface.
                if (x < rect.left + rect.width * 0.43) return false;
                if (lookOwner !== null) return true;
                focusGameplay(target);
                lookOwner = identifier;
                activeTouches.set(identifier, {role: "look", element: canvas, x: x, y: y});
                return true;
            }
            const role = element.dataset.voxelRole;
            if ((inventoryOpen || paused) && role !== "button") return false;
            if (role === "move" || role === "look" || (role === "button" && element.closest(".voxel-gameplay"))) {
                focusGameplay(target);
            }
            if (role === "move") {
                if (joystickOwner !== null) return true;
                joystickOwner = identifier;
                activeTouches.set(identifier, {role: role, element: element});
                moveStick(x, y);
            } else if (role === "look") {
                if (lookOwner !== null) return true;
                lookOwner = identifier;
                activeTouches.set(identifier, {role: role, element: element, x: x, y: y});
            } else if (role === "button") {
                const key = element.dataset.voxelHeld;
                if (key) {
                    activeTouches.set(identifier, {role: role, key: key, element: element});
                    hold(key, identifier);
                } else {
                    // Menu actions release existing gestures before recording this
                    // button, so opening a menu cannot leave a held movement key.
                    tapAction(element.dataset.voxelAction);
                    activeTouches.set(identifier, {role: role, element: element});
                }
                buttonActive(element, true);
            }
            return true;
        }

        function move(identifier, x, y) {
            const touch = activeTouches.get(identifier);
            if (!touch) return false;
            if (touch.role === "move") moveStick(x, y);
            if (touch.role === "canvas-ui") updateCanvasPointer(touch.element, x, y);
            if (touch.role === "look") {
                state.lookX += x - touch.x;
                state.lookY += y - touch.y;
                touch.x = x;
                touch.y = y;
                changed();
            }
            return true;
        }

        function consume(event) {
            if (event.cancelable) event.preventDefault();
            event.stopImmediatePropagation();
        }

        function keyboardBinding(event) {
            const codes = {
                KeyW: "w", KeyA: "a", KeyS: "s", KeyD: "d", Space: "space",
                ShiftLeft: "shift", ShiftRight: "shift",
                ControlLeft: "control", ControlRight: "control",
                Backspace: "left mouse", Delete: "left mouse",
                Enter: "right mouse", NumpadEnter: "right mouse",
                ArrowLeft: "look:left", ArrowRight: "look:right",
                ArrowUp: "look:up", ArrowDown: "look:down"
            };
            // Use physical positions for WASD even on another keyboard layout.
            // Older WebViews without `code` still accept the named keys.
            if (event.code && event.code !== "Unidentified") {
                return codes[event.code] ? {key: codes[event.code], id: event.code} : null;
            }
            const named = String(event.key || "").toLowerCase();
            const fallback = {w: "w", a: "a", s: "s", d: "d", " ": "space",
                spacebar: "space", shift: "shift", control: "control",
                backspace: "left mouse", delete: "left mouse",
                enter: "right mouse", return: "right mouse",
                arrowleft: "look:left", arrowright: "look:right",
                arrowup: "look:up", arrowdown: "look:down",
                left: "look:left", right: "look:right", up: "look:up", down: "look:down"};
            return fallback[named] ? {key: fallback[named], id: named + ":" + (event.location || 0)} : null;
        }

        function editableTarget(target) {
            return !!(target && (target.isContentEditable ||
                (typeof target.closest === "function" && target.closest(
                    'input, textarea, select, [role="textbox"], [contenteditable]:not([contenteditable="false"])'
                ))));
        }

        function releaseKeyboard() {
            keyboardKeys.forEach(function (key, id) {
                if (!isLookKey(key)) release(key, "keyboard:" + id);
            });
            keyboardKeys.clear();
            lastKeyboardLookTime = null;
        }

        function isLookKey(key) { return key.indexOf("look:") === 0; }

        function advanceKeyboardLook(timestamp) {
            const keys = Array.from(keyboardKeys.values());
            if (!root || inventoryOpen || paused || document.hidden || editableTarget(document.activeElement) ||
                !keys.some(isLookKey)) {
                lastKeyboardLookTime = null;
                return;
            }
            const previous = lastKeyboardLookTime;
            lastKeyboardLookTime = timestamp;
            if (previous === null) return;
            const seconds = (timestamp - previous) / 1000;
            // Drop suspension/long-frame gaps instead of catching up in one turn.
            if (!Number.isFinite(seconds) || seconds <= 0 || seconds > 0.25) return;
            let x = Number(keys.includes("look:right")) - Number(keys.includes("look:left"));
            let y = Number(keys.includes("look:down")) - Number(keys.includes("look:up"));
            const length = Math.hypot(x, y);
            if (!length) return;
            x /= length;
            y /= length;
            const canvas = document.getElementById("canvas");
            const height = canvas && canvas.height > 0 ? canvas.height : 540;
            // Python divides by render height and uses default sensitivity 40:
            // 2.25 render heights/second produces 90 degrees/second of rotation.
            const distance = height * 2.25 * seconds;
            state.lookX += x * distance;
            state.lookY += y * distance;
            changed();
        }

        // Capture before SDL's keyboard listener: one press enters the same
        // queue as touch, while key owners keep simultaneous inputs independent.
        window.addEventListener("keydown", function (event) {
            if (event.metaKey || event.altKey || editableTarget(event.target) || event.isComposing) {
                releaseKeyboard();
                flush(true);
                return;
            }
            const binding = keyboardBinding(event);
            if (!root || !binding) return;
            // Keep keyboard activation of focused UI buttons accessible.
            if ((binding.key === "space" || binding.key === "right mouse") &&
                event.target && typeof event.target.closest === "function" &&
                event.target.closest('button, a[href], [role="button"]')) return;
            consume(event);
            if (inventoryOpen || paused || event.repeat || keyboardKeys.has(binding.id)) return;
            keyboardKeys.set(binding.id, binding.key);
            if (isLookKey(binding.key)) lastKeyboardLookTime = null;
            else hold(binding.key, "keyboard:" + binding.id);
            flush(true);
        }, {capture: true, passive: false});
        window.addEventListener("keyup", function (event) {
            const binding = keyboardBinding(event);
            if (!binding || !keyboardKeys.has(binding.id)) return;
            const key = keyboardKeys.get(binding.id);
            if (isLookKey(key)) lastKeyboardLookTime = null;
            else release(key, "keyboard:" + binding.id);
            keyboardKeys.delete(binding.id);
            consume(event);
            flush(true);
        }, {capture: true, passive: false});
        document.addEventListener("focusin", function (event) {
            if (!editableTarget(event.target)) return;
            releaseKeyboard();
            flush(true);
        }, true);

        // Register immediately at document start, before the generic runtime's
        // DOMContentLoaded touch-to-mouse bridge installs its capture listeners.
        window.addEventListener("touchstart", function (event) {
            let handled = false;
            Array.from(event.changedTouches).forEach(function (touch) {
                handled = begin("touch:" + touch.identifier, touch.target, touch.clientX, touch.clientY) || handled;
            });
            if (handled) { consume(event); flush(true); }
        }, {capture: true, passive: false});

        window.addEventListener("touchmove", function (event) {
            let handled = false;
            Array.from(event.changedTouches).forEach(function (touch) {
                handled = move("touch:" + touch.identifier, touch.clientX, touch.clientY) || handled;
            });
            if (handled) { consume(event); flush(true); }
        }, {capture: true, passive: false});

        function finishTouches(event) {
            let handled = false;
            Array.from(event.changedTouches).forEach(function (touch) {
                const identifier = "touch:" + touch.identifier;
                if (!activeTouches.has(identifier)) return;
                handled = true;
                if (activeTouches.get(identifier).role === "canvas-ui") move(identifier, touch.clientX, touch.clientY);
                releaseTouch(identifier);
            });
            if (handled) { consume(event); flush(true); }
        }
        window.addEventListener("touchend", finishTouches, {capture: true, passive: false});
        window.addEventListener("touchcancel", finishTouches, {capture: true, passive: false});

        // Pointer Events support a trackpad, mouse or Pencil without duplicating
        // the Touch Events used for concurrent fingers in WKWebView.
        window.addEventListener("pointerdown", function (event) {
            if (event.pointerType === "touch" || (event.pointerType === "mouse" && event.button !== 0)) return;
            if (!begin("pointer:" + event.pointerId, event.target, event.clientX, event.clientY)) return;
            const element = controlFor(event.target);
            try { (element || event.target).setPointerCapture(event.pointerId); } catch (_) {}
            consume(event);
            flush(true);
        }, {capture: true, passive: false});
        window.addEventListener("pointermove", function (event) {
            if (event.pointerType === "touch") return;
            if (!move("pointer:" + event.pointerId, event.clientX, event.clientY)) return;
            consume(event);
            flush(true);
        }, {capture: true, passive: false});
        function finishPointer(event) {
            const identifier = "pointer:" + event.pointerId;
            if (!activeTouches.has(identifier)) return;
            if (activeTouches.get(identifier).role === "canvas-ui") move(identifier, event.clientX, event.clientY);
            releaseTouch(identifier);
            consume(event);
            flush(true);
        }
        window.addEventListener("pointerup", finishPointer, {capture: true, passive: false});
        window.addEventListener("pointercancel", finishPointer, {capture: true, passive: false});
        window.addEventListener("lostpointercapture", finishPointer, {capture: true, passive: false});
        window.addEventListener("blur", releaseAll);
        window.addEventListener("pagehide", releaseAll);
        window.addEventListener("resize", releaseAll);
        document.addEventListener("visibilitychange", function () {
            if (document.hidden) releaseAll();
        });

        function install() {
            if (root || !document.body) return;
            const style = document.createElement("style");
            style.id = "voxel-ios-controls-style";
            style.setAttribute("nonce", "ursina-runtime");
            style.textContent = `
                #voxel-ios-controls {
                    --voxel-safe-left: max(12px, env(safe-area-inset-left));
                    --voxel-safe-right: max(12px, env(safe-area-inset-right));
                    --voxel-safe-bottom: max(10px, env(safe-area-inset-bottom));
                    position: fixed; inset: 0; z-index: 2147483000;
                    pointer-events: none; touch-action: none;
                    font: 600 12px/1.15 -apple-system, BlinkMacSystemFont, sans-serif;
                    color: white; -webkit-user-select: none; user-select: none;
                    -webkit-touch-callout: none;
                }
                #voxel-ios-controls * { box-sizing: border-box; }
                #voxel-ios-controls button {
                    appearance: none; -webkit-appearance: none; pointer-events: auto;
                    touch-action: none; min-width: 44px; min-height: 44px;
                    border: 1px solid rgba(255,255,255,.55); border-radius: 12px;
                    background: rgba(18,27,34,.64); color: white; padding: 8px;
                    font: inherit; box-shadow: 0 2px 9px rgba(0,0,0,.18);
                    text-shadow: 0 1px 2px rgba(0,0,0,.5);
                }
                #voxel-ios-controls button.is-held { background: rgba(103,165,103,.86); border-color: white; }
                #voxel-ios-controls button:focus-visible { outline: 3px solid #d9ffc4; outline-offset: 2px; }
                #voxel-ios-controls .voxel-top {
                    position: absolute; top: max(10px, env(safe-area-inset-top));
                    right: var(--voxel-safe-right); display: flex; gap: 8px;
                }
                #voxel-ios-controls .voxel-look {
                    position: absolute; left: 43%; right: 0; top: 0; bottom: 0;
                    pointer-events: auto; touch-action: none;
                }
                #voxel-ios-controls .voxel-look-hint {
                    position: absolute; right: var(--voxel-safe-right);
                    top: max(65px, calc(env(safe-area-inset-top) + 54px));
                    opacity: .68; font-size: 11px; text-shadow: 0 1px 3px black;
                }
                #voxel-ios-controls .voxel-joystick {
                    position: absolute; left: var(--voxel-safe-left);
                    bottom: calc(var(--voxel-safe-bottom) + 65px);
                    width: 134px; height: 134px; border-radius: 50%;
                    border: 2px solid rgba(255,255,255,.42);
                    background: rgba(18,27,34,.31); pointer-events: auto; touch-action: none;
                    display: grid; place-items: center;
                }
                #voxel-ios-controls .voxel-stick {
                    width: 58px; height: 58px; border: 2px solid rgba(255,255,255,.76);
                    border-radius: 50%; background: rgba(245,248,239,.35);
                    pointer-events: none; will-change: transform;
                }
                #voxel-ios-controls .voxel-move-hint {
                    position: absolute; bottom: 7px; font-size: 10px;
                    color: rgba(255,255,255,.82); pointer-events: none;
                }
                #voxel-ios-controls .voxel-actions {
                    position: absolute; right: var(--voxel-safe-right);
                    bottom: calc(var(--voxel-safe-bottom) + 65px);
                    display: grid; grid-template-columns: repeat(3, 52px); gap: 8px;
                }
                #voxel-ios-controls .voxel-actions button { min-height: 48px; padding: 5px; }
                #voxel-ios-controls .voxel-actions .voxel-primary { min-height: 59px; background: rgba(49,76,54,.79); }
                #voxel-ios-controls .voxel-hotbar {
                    position: absolute; bottom: calc(var(--voxel-safe-bottom) + 70px); left: 50%;
                    transform: translateX(-50%); display: flex; gap: 4px;
                    padding: 4px; border-radius: 12px; background: rgba(12,18,24,.38);
                }
                #voxel-ios-controls .voxel-slot { min-width: 32px; width: 32px; min-height: 40px; border-radius: 7px; padding: 0; }
                #voxel-ios-controls .voxel-slot.is-selected { border: 2px solid #e2ffc6; background: rgba(104,143,76,.84); }
                #voxel-ios-controls.is-ui-open .voxel-gameplay { display: none; }
                @media (max-height: 420px) {
                    #voxel-ios-controls .voxel-joystick { width: 116px; height: 116px; }
                    #voxel-ios-controls .voxel-stick { width: 50px; height: 50px; }
                    #voxel-ios-controls .voxel-actions { grid-template-columns: repeat(3, 50px); gap: 6px; }
                }
                @media (max-width: 360px) {
                    #voxel-ios-controls .voxel-joystick { width: 116px; height: 116px; }
                    #voxel-ios-controls .voxel-actions { grid-template-columns: repeat(3, 46px); gap: 5px; }
                    #voxel-ios-controls .voxel-slot { min-width: 29px; width: 29px; }
                }
                @media (orientation: portrait) {
                    #voxel-ios-controls .voxel-hotbar { bottom: var(--voxel-safe-bottom); }
                    #voxel-ios-controls .voxel-joystick,
                    #voxel-ios-controls .voxel-actions { bottom: calc(var(--voxel-safe-bottom) + 56px); }
                }
            `;
            (document.head || document.documentElement).appendChild(style);
            root = document.createElement("div");
            root.id = "voxel-ios-controls";
            root.setAttribute("data-ursina-runtime-control", "");
            root.setAttribute("role", "group");
            root.setAttribute("aria-label", "Game controls: WASD to move, arrow keys to look");
            root.innerHTML = `
                <div class="voxel-look voxel-gameplay" data-voxel-role="look" aria-hidden="true"></div>
                <div class="voxel-look-hint voxel-gameplay" aria-hidden="true">Drag or use arrow keys to look</div>
                <div class="voxel-joystick voxel-gameplay" data-voxel-role="move" role="group" aria-label="Movement joystick">
                    <div class="voxel-stick"></div><span class="voxel-move-hint">MOVE</span>
                </div>
                <div class="voxel-actions voxel-gameplay">
                    <button type="button" data-voxel-role="button" data-voxel-held="control" aria-label="Hold to sprint" aria-pressed="false">Sprint</button>
                    <button type="button" data-voxel-role="button" data-voxel-held="shift" aria-label="Hold to sneak" aria-pressed="false">Sneak</button>
                    <button type="button" data-voxel-role="button" data-voxel-action="r" aria-label="Eat food">Eat</button>
                    <button type="button" class="voxel-primary" data-voxel-role="button" data-voxel-held="left mouse" aria-label="Hold to attack or mine" aria-pressed="false">Attack</button>
                    <button type="button" class="voxel-primary" data-voxel-role="button" data-voxel-held="right mouse" aria-label="Hold to place or use" aria-pressed="false">Place</button>
                    <button type="button" class="voxel-primary" data-voxel-role="button" data-voxel-held="space" aria-label="Jump" aria-pressed="false">Jump</button>
                    <button type="button" data-voxel-role="button" data-voxel-action="q" aria-label="Previous hotbar page">Prev page</button>
                    <button type="button" data-voxel-role="button" data-voxel-action="tab" aria-label="Next hotbar page">Next page</button>
                </div>
                <div class="voxel-hotbar voxel-gameplay" role="group" aria-label="Hotbar slots"></div>
                <div class="voxel-top">
                    <button type="button" data-voxel-role="button" data-voxel-action="__voxel_save__" aria-label="Save game">Save</button>
                    <button type="button" data-voxel-role="button" data-voxel-action="e" aria-pressed="false">Inventory</button>
                    <button type="button" data-voxel-role="button" data-voxel-action="escape" aria-pressed="false">Pause</button>
                </div>
            `;
            const hotbar = root.querySelector(".voxel-hotbar");
            for (let slot = 1; slot <= 9; slot += 1) {
                const button = document.createElement("button");
                button.type = "button";
                button.className = "voxel-slot" + (slot === 1 ? " is-selected" : "");
                button.dataset.voxelRole = "button";
                button.dataset.voxelAction = String(slot);
                button.textContent = String(slot);
                button.setAttribute("aria-label", "Hotbar slot " + slot);
                button.setAttribute("aria-pressed", slot === 1 ? "true" : "false");
                hotbar.appendChild(button);
            }
            document.body.appendChild(root);
            joystick = root.querySelector(".voxel-joystick");
            stick = root.querySelector(".voxel-stick");
            renderSelectedSlot();
            renderUIState();
            root.addEventListener("contextmenu", consume);
            root.addEventListener("click", function (event) {
                const button = controlFor(event.target);
                if (!button || button.dataset.voxelRole !== "button") return;
                consume(event);
                // VoiceOver and keyboard activate buttons with detail 0; actual
                // pointer/touch presses have already been handled above.
                if (event.detail !== 0) return;
                const key = button.dataset.voxelHeld;
                if (key) {
                    const owner = "accessibility:" + nextActionID;
                    hold(key, owner);
                    buttonActive(button, true);
                    setTimeout(function () {
                        release(key, owner);
                        buttonActive(button, Array.from(activeTouches.values()).some(function (other) { return other.element === button; }));
                        flush(true);
                    }, 100);
                } else tapAction(button.dataset.voxelAction);
                flush(true);
            });
            flush(true);
        }

        if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", install, {once: true});
        else install();
        function frame(timestamp) {
            advanceKeyboardLook(timestamp);
            flush(false);
            window.requestAnimationFrame(frame);
        }
        window.requestAnimationFrame(frame);
        // RAF pauses in the background. A final release is also written by the
        // visibility handler, with this interval covering late FS readiness.
        setInterval(function () { flush(false); }, 500);
    }());
    """#
}
