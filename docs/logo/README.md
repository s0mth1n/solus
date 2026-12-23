# The Stick logo

The logo is a stick with a single leaf. The artwork is still to come.

When it arrives, it goes in three places:

- `docs/logo/stick.png`: the square master, at least 1024 by 1024, on a transparent background.
- The Telegram bot's picture, set in BotFather from the same file.
- The Android launcher icon. The app sets none today (no `android:icon` in `AndroidManifest.xml`, so Android shows its default), so adding it means `mipmap-*/ic_launcher.png` made from the master at each density and `android:icon="@mipmap/ic_launcher"` on the application.

Until then the app shows Android's default icon and the bot keeps its current picture.
