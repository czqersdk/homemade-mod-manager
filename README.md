# Homemade Mod Manager

Browse, install, switch off and update mods for Cyberpunk 2077, Garry's Mod and over 300 other games.
Made by scei.

![Browsing mods](screenshots/browse.png)

This is a beta, so expect some rough edges.

## Get it

**The easy way:** download `HomemadeModManager.exe` from the Releases page and run it. It's for
Windows 10 and 11. Windows may warn you about an unknown publisher, because the .exe isn't signed.

**From the code:** install Python, then run:

```
pip install -r requirements.txt
```

After that, double-click `homemade_mod_manager.pyw`. To make the .exe yourself, run `build_exe.bat`.

Cyberpunk mods and archives from your Downloads folder need WinRAR. Mods installed from
Thunderstore inside the app don't. If the app can't find WinRAR, set it in **Settings**.

If Windows blocks writing to the game folder, the app offers to restart as admin.

## Games

Pick a game in the top left. The list shows the supported games it found in Steam and Epic. If one
is missing, choose **Add a game...** and pick the folder with its .exe.

| Game | Mods come from |
|---|---|
| Cyberpunk 2077 | Nexus Mods |
| Games that use BepInEx or MelonLoader, such as GoreBox, How to Fish and BRUTALISTICK VR | Thunderstore |
| Garry's Mod | Your own files, local addons only |

Every game has its own mod list. Thunderstore needs no login, and **Install** also gets everything
the mod needs, including BepInEx or MelonLoader. Mods go straight into the game folder, so start
the game any way you like. Mods you installed with r2modman stay in r2modman and aren't listed here.

### Garry's Mod

The app manages what's in `garrysmod/addons`. It doesn't touch Workshop addons, and there's no Browse
tab for this game. **Install** takes archives, addon folders, .gma files and .bsp maps from your
Downloads folder. Addons you already have show up in **My mods** by themselves.

An addon is its whole folder, including files you add to it later. Uninstalling one moves it to the
Recycle Bin. If it shares files or its folder with another addon, only its own files are deleted.

## The tabs

![My mods](screenshots/my_mods.png)

**My mods** lists what's in the game. Click a mod's switch to turn it off without uninstalling it.
The strip on top shows whether the mod loaders are there, and for Cyberpunk whether they work with
your game version. **More** can add mods
that were already in the game, switch everything on or off, and copy your mod list.

**Install** shows mods in your Downloads folder: .zip, .rar, .7z and folders you already
extracted. Use **Install all new**, or pick some and use **Install selected**.

| Status | Meaning |
|---|---|
| New | Ready to install |
| Installed | Already added |
| Needs manual install | The Details column says why. If it contains several versions, install it to pick one |
| Not a mod for this game | Left alone |

Archives for BepInEx and MelonLoader games don't say which game they're for, so they always show
**Needs manual install**. Select one and install it to confirm it's for the game you picked.

**Browse** searches the game's mod site. A mod's page shows what else it needs and which files it has.
Looking around works without logging in.

**Settings** has the folders and switches. **Credits** says who made what.

Shortcuts: F5 refresh, Ctrl+F search, Space on/off, Delete uninstall.

## Downloading from Nexus

**Log in** (top right) asks for your personal API key, which is how Nexus Mods logs apps in. The
button opens the page where you can copy it. It's stored encrypted for your Windows account.

- **Premium**: **Install** downloads and installs the file.
- **Free**: Nexus only lets free accounts start downloads on its website. **Install** opens the
  right page, you press **Slow download**, and the mod installs here by itself.

For free downloads the app has to open "Mod manager download" links. It asks before it takes them
over. Links for other games still go to the program you used before, and the switch in Settings
gives everything back.

## Thunderstore website

Turn on **Install from 'Install with App' buttons on Thunderstore** in Settings, and that button
on the website installs the mod here, along with everything it needs. The app picks the right game
by itself, and tells you if the game isn't on your PC. It's off until you turn it on. Turning it off
gives the links back to the manager that had them before.

## Good to know

- Close the game before changing mods.
- Replacing an existing file always asks first. The old file is backed up and comes back when you
  uninstall the mod or turn it off.
- When two mods have the same file, the newest one wins. **Win conflicts** puts a mod on top.
- A settings file made for an older game version can stop the game from starting. The app warns
  you before installing one.
- CET 1.39.0 breaks when mods are on in the game's own Mods menu. My mods shows a warning.
- Extracted folders are moved: once every file is in the game, the leftover folder goes to the
  Recycle Bin. Archives are never deleted.
- Empty folders are deleted from Cyberpunk's mod locations. Standard ones such as
  `archive/pc/mod` stay.
- Files a mod creates while you play are not tracked and stay after uninstalling.

## Files it creates

The .exe keeps its files in `%LOCALAPPDATA%\HomemadeModManager`, unless there's an `installed.json`
next to it. The script keeps them next to itself. **Open app folder** in Settings takes you there.

Keep these:

- `installed.json`: every mod and its files
- `backups/`: original versions of replaced files
- `turned_off/`: the files of mods that are switched off

The rest can be deleted: `settings.json`, `nexus_login.json` (logs you out), `cache/` (pictures),
`games.json` (the list of supported games) and `links/`.

## Problems

Open an issue and include what the log at the bottom of the window says. Never post your API key or
`nexus_login.json`.

## License

MIT, see [LICENSE](LICENSE). This is a fan-made tool. It isn't affiliated with or endorsed by any
game's developer or publisher, Nexus Mods or Thunderstore.
