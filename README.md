# Voxel Clone

Explore villages, craft a boat and travel through the Nether in search of the Ender Dragon. This survival game uses Ursina and a shared game world implementation for iPhone, iPad and the web. The public edition uses original placeholder textures, creature and boat models, music, sound effects and ending text.

[Play in your browser](https://ursina-demos.github.io/minecraft/play/) · [Try Elytra flight](https://ursina-demos.github.io/minecraft/test.html) · [Download the unsigned iOS app](https://ursina-demos.github.io/minecraft/downloads/VoxelCloneIOS-UNSIGNED-arm64.ipa) · [Get the full project source from the release](https://github.com/ursina-demos/minecraft/releases/tag/v1.1.1-portrait)

The browser saves your world on the device and browser you use to play. The arm64 IPA runs on iPhone and iPad with iOS or iPadOS 17 or later. To install it, sign it with your Apple development certificate and a matching provisioning profile.

## Controls

| Key | Action |
| --- | --- |
| WASD | Move |
| Arrow keys | Look around |
| Space | Jump |
| Delete or Backspace | Mine or attack |
| Enter | Place or use |
| Shift | Sneak or leave a boat |
| Control | Sprint |

On a touchscreen, use the joystick to move, drag to look around and tap the action buttons.

The Elytra flight test opens a fresh practice world each time. Start with wings equipped, walk past the striped edge of the platform, then press Space or tap Jump while falling. Use the arrow keys or drag to steer. Look down to gain speed and up to climb. Choose **Flight guide → Restart flight** to return to the platform.

## Build from source

Clone this repository or choose **Source code (zip)** on the release page. It includes the Xcode project, the Python game, the prepared game files, the WebAssembly runtime and scripts for generating artwork and audio. The IPA is a separate download.

For an iOS build, open `Exports/VoxelCloneIOS/VoxelCloneIOS.xcodeproj` on a Mac with Xcode. Select the `VoxelCloneIOS` scheme. The full source archive includes build and signing instructions in `Exports/VoxelCloneIOS/README.md`.

To run the website locally, run the following commands from the extracted project directory with Python 3 installed. The site builder includes the IPA in the website's downloads directory and uses a new or empty output directory.

```sh
mkdir -p docs/downloads
curl -fL https://github.com/ursina-demos/minecraft/releases/download/v1.1.1-portrait/VoxelCloneIOS-UNSIGNED-arm64.ipa \
  -o docs/downloads/VoxelCloneIOS-UNSIGNED-arm64.ipa
python3 scripts/build_pages.py _site
python3 -m http.server 8080 --bind 127.0.0.1 --directory _site
```

Open [the local game](http://127.0.0.1:8080/play/). To build after editing the Python game or its assets, run `python3 scripts/package_voxel_clone_payload.py` before rebuilding the website or app.

See the [game artwork and audio credits](https://ursina-demos.github.io/minecraft/notices/game-assets.txt) for the asset sources. The full project archive includes runtime licenses in `third-party/`.
