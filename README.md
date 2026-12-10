# Audiobook Maker

Turns a DRM-free ebook (EPUB, TXT or Markdown) into an audiobook using the voices built into your Mac. A narrator voice reads the story, and characters get their own voices when they speak (male or female voices where the book makes that clear).

You get:

- one audio file per chapter (`.m4a`), and
- one complete audiobook file (`.m4b`) with the cover, title, author and every chapter named, ready for an audiobook app.

Nothing extra needs to be installed. It uses only Python and the voices and audio tools that come with macOS.

It does not work with copy-protected (DRM) books, such as purchases from Kindle or Apple Books.

## First-time setup

1. **Download better voices (recommended).** Open System Settings, then Accessibility, then Spoken Content. Next to System Voice, choose Manage Voices. Under English, download a few voices marked "Premium" or "Enhanced," for example Ava, Zoe, Evan and Nathan. Without these, the book is read by older, robotic-sounding voices. Get at least one male and one female voice so characters can be matched.
2. **Download the tool.** On this GitHub page, find "Releases" on the right side, open the latest release, and download **Audiobook-Maker.zip**. Double-click it to unzip. (Use this zip rather than the green Code button. The zip keeps the launcher ready to double-click.)
3. **Allow the launcher to open.** Double-click `Make Audiobook.command`. macOS will say it "could not verify" the file. Click Done, then open System Settings, then Privacy & Security, scroll to the bottom, and click **Open Anyway** next to "Make Audiobook.command." Enter your Mac password, then double-click the file again and choose Open. You only do this once.
4. If a window asks to install "command line developer tools," click Install. This is Apple's free Python. When it finishes, double-click `Make Audiobook.command` again.

## Making an audiobook

1. Double-click `Make Audiobook.command`.
2. Choose your book file.
3. Choose **Short sample** to hear a few minutes first, or **Whole book**. A full novel can take an hour or more. Your Mac stays awake while it works. If it is interrupted, run it again and it picks up where it stopped.
4. The finished audiobook is saved in a new folder next to your book, named after the book with "(audiobook)" at the end.

## Changing voices

The folder with your audiobook contains `cast.json`. It lists the narrator, each character and the voice chosen for them, plus every voice available on your Mac. Open it in TextEdit, change any voice name to another one from the list, save, and run the tool again on the same book. Only the chapters that need it are remade.

Speakers are worked out from phrases like "said Mary" and "she whispered," so a few lines may go to the wrong character.

## Listening on an iPhone

Install the free app **BookPlayer** from the App Store. On your Mac, right-click the `.m4b` file, choose Share, then AirDrop, and send it to your iPhone. When the phone asks which app to use, choose BookPlayer. It plays with the screen locked and has chapter skipping, bookmarks, speed control and a sleep timer.

## Using Terminal instead (optional)

```
python3 make_audiobook.py "My Book.epub"            # whole book
python3 make_audiobook.py "My Book.epub" --sample   # short sample
python3 make_audiobook.py "My Book.epub" --cast     # only show the cast and voices
python3 make_audiobook.py "My Book.epub" --rate 190 # faster reading (words per minute)
```
