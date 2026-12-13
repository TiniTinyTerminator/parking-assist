PARKING LANES - installable app (one phone, works offline)

1) PUT IT ONLINE (once, free)
   An app like this must be opened from an https address once before it can be installed.
   Easiest: go to https://app.netlify.com/drop on a computer, make a free account,
   and drag this whole unzipped folder onto the page. You get a link like
   https://something.netlify.app
   (GitHub Pages also works: upload these files to a repository and turn on Pages.)

2) INSTALL ON ANDROID
   Open that link in Chrome on your phone.
   Tap "Install app" in Settings at the bottom of the page,
   or Chrome menu (three dots) > Install app / Add to Home screen.
   It gets its own icon and opens full screen. After that it works without internet.

3) WANT A REAL .APK FILE INSTEAD?
   Go to https://www.pwabuilder.com, paste your link from step 1,
   choose Package for stores > Android > Download.
   The zip it gives you contains an .apk you can copy to the phone and install
   (allow "install unknown apps" for your file manager when Android asks).

Notes
- Everything is saved on the phone itself. Clearing Chrome's site data or
  uninstalling the app wipes the lane states.
- Files: index.html (the app), manifest.webmanifest (name and icon),
  sw.js (makes it work offline), icon-*.png (app icons).
