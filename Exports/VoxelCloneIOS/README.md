# Voxel Clone for iOS

The Xcode project builds Voxel Clone for iPhone and iPad on iOS 17 and later. The app runs the Python game with its bundled CPython, Panda3D and Ursina WebAssembly runtime. The first launch starts a fresh world. This unsigned arm64 build uses the bundle identifier `org.voxelclone.game`.

## Controls

Use WASD to move, the arrow keys to look around, Space to jump, Shift to sneak or leave a boat, and Control to sprint. Hold Delete or Backspace to mine or attack. Press Enter to place a block or use an item. Touch controls are available on the game screen.

Equip Elytra in the chest slot, then press Space or tap Jump while falling to open the wings. Look down to gain speed and up to trade speed for height.

## Build the app

Run the following command from the project root on a Mac with Xcode and the iOS SDK. The Xcode project references the shared Swift files under `UrsinaEditorIOS/` and the runtime notices under `third-party/`.

```sh
xcodebuild \
  -project Exports/VoxelCloneIOS/VoxelCloneIOS.xcodeproj \
  -scheme VoxelCloneIOS \
  -configuration Release \
  -destination 'generic/platform=iOS' \
  -derivedDataPath .build/DeviceRelease \
  CODE_SIGNING_ALLOWED=NO build
```

Package the resulting app as an unsigned IPA using a fresh temporary directory.

```sh
stage_dir="$(mktemp -d)"
mkdir "$stage_dir/Payload"
ditto --norsrc --noextattr --noacl \
  .build/DeviceRelease/Build/Products/Release-iphoneos/VoxelCloneIOS.app \
  "$stage_dir/Payload/VoxelCloneIOS.app"
ditto -c -k --norsrc --noextattr --noacl --keepParent \
  "$stage_dir/Payload" .build/VoxelCloneIOS-UNSIGNED-arm64.ipa
unzip -tq .build/VoxelCloneIOS-UNSIGNED-arm64.ipa
```

Installation on a physical iPhone or iPad requires your own Apple signing identity, matching bundle identifier and provisioning profile.

## Edit the game

The Python modules and artwork are in `GameProject/`. After editing them, rebuild the packet of game files, then build the app again.

```sh
python3 scripts/package_voxel_clone_payload.py
```

The Python and rendering dependencies are listed in the [runtime notices](../../third-party/).
