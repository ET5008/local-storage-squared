# M0 spike

Throwaway measurements of the two ways to read the iPhone: AFC and WPD. The script only reads from the phone.

Run every command in PowerShell from the project folder:

```powershell
cd C:\Users\Owner\Coding_Projects\local-storage-squared
```

## 1. Set up

```powershell
winget install --id astral-sh.uv -e
```

Close and reopen PowerShell (restart VS Code if you use its terminal), go back to the project folder, then run:

```powershell
uv sync
```

On the iPhone:

- Set **Settings > Display & Brightness > Auto-Lock** to **Never** while testing. Set it back afterwards.
- Find **Transfer to Mac or PC** in the Photos settings (**Settings > Apps > Photos** on newer iOS, **Settings > Photos** on older). Note what it's set to now.
- Note whether **iCloud Photos** and **Optimize iPhone Storage** are on.

Use a data cable, plug straight into the PC (no hub), and close the Photos app, iTunes sync and other programs that might read the phone. Use the same cable and port for every step.

## 2. Check WPD without Apple's drivers (optional)

Only possible **before** you install Apple's software. With the phone plugged in and unlocked (tap **Allow** if asked):

```powershell
uv run python spike/m0_benchmark.py probe
Copy-Item spike\results\probe.json spike\results\probe-no-driver.json
```

It should end with an error about Apple's device service. The `WPD Apple devices` line above the error is the result: a device name means Windows sees the phone without Apple's drivers. This does not show that files can be read that way.

## 3. Install Apple's drivers and connect

Install **Apple Devices** from the Microsoft Store, open it, plug in the phone, unlock it and tap **Trust**. Then close the app and run:

```powershell
uv run python spike/m0_benchmark.py probe
```

Trusting creates a pairing record on the phone and PC. This is Apple's normal pairing, and the script writes no files to the phone.

## 4. Keep Originals comparison

Set **Transfer to Mac or PC** to **Automatic**. Unplug, replug, unlock, then:

```powershell
uv run python spike/m0_benchmark.py snapshot --label automatic
```

Switch to **Keep Originals**. Unplug, replug, unlock, then:

```powershell
uv run python spike/m0_benchmark.py snapshot --label keep-originals
uv run python spike/m0_benchmark.py compare automatic keep-originals
```

Don't take or delete photos between the two snapshots. **Leave the setting on Keep Originals for the remaining steps.**

## 5. Listing speed and edited photos

```powershell
uv run python spike/m0_benchmark.py list
uv run python spike/m0_benchmark.py edits
```

`list` walks the whole library five times over AFC and once over WPD. WPD may take several minutes on a large library.

For `edits` to be useful, have at least one photo that you cropped or filtered on the phone.

## 6. Speed test

```powershell
uv run python spike/m0_benchmark.py bench
```

This reads about 54 GB in total: 15 sweep runs plus 2 repeats at 2 GB each, then a 10 GB run for each path. At 35 MB/s that is about 26 minutes, plus listing time. Faster connections take less. The data is hashed and thrown away, so it needs no disk space.

If the library has less than about 12 GB of media, the samples are smaller or overlap, and the results file records this.

If `bench` stops partway, finished runs are already saved. Replug, unlock and run it again.

### Optional: include USB drive writes

Replace `E:\` with your USB drive. It needs a few GB free. The script writes into a new `m0-tmp-...` folder, deletes each file after timing it, then removes the folder.

```powershell
uv run python spike/m0_benchmark.py bench --write-to E:\ --sweep-gb 0.5 --full-gb 10
```

If you kill the script, delete the leftover `m0-tmp-...` folder yourself.

## 7. Send results

Tell me when you're done and I'll read `spike\results\`. Include:

- iPhone model, cable and port (USB 2 or USB 3)
- The iCloud Photos and Optimize iPhone Storage settings
- Any error text you saw

The results contain your phone's file names. `probe` also records the iOS version, the model and the name Windows shows for the phone, which may be the name you gave it. The folder is excluded from git.

If you changed **Transfer to Mac or PC** or **Auto-Lock**, set them back now.
