# Local Portrait Studio: user guide

Make a professional profile picture from your own photo: change your clothes or the background with AI,
right on your Mac. Your photos never leave your computer.

## 1. Install

1. Open the file **LocalPortraitStudio….dmg** you received (double-click it).
2. In the window that opens, drag **Local Portrait Studio** onto the **Applications** folder.
3. Open your **Applications** folder and double-click **Local Portrait Studio**.

**If your Mac says it can't check the app for malicious software.** The app comes from a student
team and may not be registered with Apple. You only need to do this once:

* **macOS 15 (Sequoia) or newer:** click **Done**. Open **System Settings → Privacy & Security**, scroll
  down, click **Open Anyway** next to Local Portrait Studio, and confirm with your password.
* **macOS 14 (Sonoma) or older:** right-click (or Control-click) the app in Applications, choose
  **Open**, then click **Open**.

You need a Mac with Apple Silicon (M1 or newer), macOS 12 or newer and about 6 GB of free disk space.

## 2. First start: the Setup Assistant

The first time, a short assistant explains the app and sets up the **AI model**, the part that
does the editing.

* If your copy of the app already includes the model, there is nothing to do.
* Otherwise choose **Download it now**. It is about 2.7 GB and usually takes 3 to 10 minutes. You can
  click **Pause** and continue later; it picks up where it stopped. This is the only time the app uses
  the internet. It downloads model files from Hugging Face (a public library of AI models) and sends
  nothing about you or your photos.
* Got the model on a USB stick? Choose **I have the model on a drive or in a folder**.
* Just curious? **Look around first** starts a demo without AI. You can set up the model later
  (Settings → Set up or change model).

After setup you can switch off Wi-Fi. Editing never needs the internet.

![Setting up the AI model](screenshots/setup_model.png)

## 3. Edit a photo

1. **Import.** Click **Import a photo** on the Home page, or drag a photo onto the window. JPEG, PNG,
   HEIC (iPhone) and other common formats work. Your original file is only read, never changed.
2. **Frame.** A square is placed around your face automatically. This square becomes your profile
   picture. To change it, click **Adjust** and drag the square or its corners.
3. **Choose what to change.** Click **Clothing** or **Background**. The area turns purple. Fix the
   edges with the **Brush** (adds) or **Eraser** (removes). Your face and hair are protected
   automatically: they are tinted light green with the label "Face & hair protected", and those pixels
   stay exactly as they are.
4. **Describe the change.** Click an idea such as **Navy blazer** or **Studio grey**, or type your own,
   for example "a white shirt with a grey jacket". Describe clothes or scenery, not the person.
5. **Generate.** Click **Generate locally**. The first time takes longer while the model loads. You
   can click **Cancel generation** at any time.
6. **Compare.** Drag the white line across the picture to compare before and after. Click
   **New variation** for another version with the same instructions.
7. **Export.** Click **Export…**, choose a name and a folder, then **Export to this Mac**. The standard
   size is 512 × 512 pixels, right for LinkedIn, university or company profiles.

![Choosing the clothing area](screenshots/editor_mask.png)

![Comparing before and after](screenshots/compare.png)

## 4. Your privacy

* **No account, no cloud, no uploads, no tracking.** The app blocks its own internet access while you
  edit. The top bar shows "Offline guard · 0 blocked".
* **Your original** is never modified, moved or deleted.
* **Working versions** are kept in a private folder (`LocalPortraitStudio` in your home folder) so you
  can come back later. To remove them, open **Privacy → Clear working files**. Your original photo and
  exported pictures are not touched. If you don't want anything saved, choose **Memory only** when you
  import a photo.
* The **Privacy** page lists every file the app has written, with its real location and size.

## 5. Problems?

| What you see | What to do |
|---|---|
| "The AI model is not set up" | Settings → **Set up or change model…** |
| Generating is very slow | Close other apps. Results take longer on Macs with 8 GB of memory. |
| The result looks black or noisy | Settings → Show advanced settings → Precision → **Full** |
| "Not enough memory" | Close other apps and choose **1** result per run |
| The edges look wrong | Paint over the edge with the Brush or Eraser and generate again |
| The face or hair changed | Keep "Protect detected face from edits" and "Keep hair unchanged" ticked (they are by default). If the app warns that your selection covers your face, choose **Protect my face** |
| Selections are rough | Settings → **Set up or change model…** and add *portrait analysis* (0.3 GB) for precise face, hair, clothes and background detection |

To check that everything works offline, turn off Wi-Fi and click **Settings → Check that everything
works offline**.

To uninstall, drag the app to the Trash. To also remove the model and working files, delete the
`LocalPortraitStudio` folder in your home folder.
