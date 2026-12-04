NspireAI - read me first
========================

NspireAI lets you chat with ChatGPT from the TI-Nspire CX II CAS calculator
through its USB cable. The PC does the talking to ChatGPT; the calculator
shows the chat. Everything is in one program: NspireAI.exe.

You need:
  - this folder (NspireAI-<version>), on the PC
  - TI-Nspire CX or CX CAS Student Software installed (for its USB driver),
    licensed or in its free trial
  - an internet connection, the calculator and its USB cable
  - a ChatGPT account on an eligible plan (Plus verified) or an OpenAI API key
No Python and no Setup are needed any more.


INSTALL (once per version)
--------------------------

1. If an older NspireAI is running: close nspire_ai on the calculator
   (Esc), then stop it (NspireAI Stop shortcut, or Stop in the old app).
2. Right-click NspireAI-<version>.zip and select Extract All. Pick a folder
   you can access and open the extracted NspireAI-<version> folder.
3. Open that folder and double-click NspireAI.exe.
   Windows may say "Windows protected your PC" the first time (the app
   is not signed): click "More info", then "Run anyway".
4. NspireAI adds itself to the Start menu and the desktop, and removes
   the old NspireAI Start / Stop / Status shortcuts. Your chats, context packs
   and ChatGPT sign-in (in %APPDATA%\NspireAI) are kept.
5. Follow Get set up on Home. Check calculator shows the model, OS and
   required files. Install on calculator copies the bundled files. To
   activate Ndless, open its installer on the calculator (see below).
6. Choose Continue with ChatGPT on Home, then sign in in your browser.
   To use an API key, enable it in Settings -> Advanced and save your key.
   Windows protects the saved key for your user. OpenAI bills API use separately.

Download Student Software from education.ti.com, install it, open it once
with the calculator plugged in, then close it before checking, copying files
or starting the bridge.


EVERY DAY
---------

1. Plug in the calculator. Make sure Student Software is closed.
2. Open NspireAI and click Start. Home shows "Ready for the calculator".
   (Settings -> "Start the bridge when NspireAI opens" saves this click.)
3. On the calculator: Home -> My Documents -> nspire_ai.
4. Ask away. Press Esc on the calculator to close nspire_ai.
5. Closing the NspireAI window keeps it running in the tray (the icon
   by the clock). To stop: Stop on Home, or tray icon -> Quit. Both
   refuse while nspire_ai is open on the calculator: press Esc there
   first. Leaving it running is fine; it stops when you shut down.


CONTEXT PACKS
-------------

A context pack is a folder of your reference files (PDF, text, Markdown).
NspireAI -> Context -> Add context pack... Give it a name (shown on the
calculator) and choose any notes, documents, slides or references.
On the calculator: cat, then c, then the pack number. Every question in
that chat sends the pack's text too: answers take a few seconds longer
and use more of your ChatGPT plan per question. Only text is sent;
figures and images are not included.


IF THE CALCULATOR IS RESET (Ndless)
-----------------------------------

Ndless (what lets the calculator run nspire_ai) is not permanent: after a
reset, or if the battery runs flat, reinstall it. Your files stay.

  1. If the calculator is frozen: push the small reset button on the back
     with a paperclip. Wait for it to restart.
  2. Home -> My Documents -> open the folder "ndless".
  3. Open "ndless_installer_4.5.5-6.2.0-6.4.0".
  4. Press any letter key when asked, until you see
     "Ndless successfully installed!".
  5. Open nspire_ai again as usual.

If opening nspire_ai shows "NavNet busy: reset the handheld if this
persists", do the reset above.

If nspire_ai or the ndless folder is missing from the calculator, copy it
back from the calculator folder next to this file:
  - calculator\nspire_ai.tns    -> My Documents on the calculator
  - calculator\ndless\*.tns     -> a folder named "ndless" in My Documents
  How: stop NspireAI (nspire_ai closed on the calculator first), open
  Student Software with the calculator plugged in, Documents workspace ->
  Content Explorer -> Connected Handhelds, drag the files onto it. Then
  close Student Software before starting NspireAI again.


PROBLEMS
--------

  "Close TI-Nspire Student Software first"
      Close it (check the taskbar), then Start again.

  "Waiting for the calculator"
      Plug it in (it must be on); try another USB port or cable.

  The calculator says it is offline
      Look at NspireAI's Home page. If the bridge is stopped, click Start.
      If it is running, close nspire_ai with Esc and open it again after
      about 20 seconds.

  ChatGPT is not signed in / the usage limit is reached
      Home -> ChatGPT -> Sign in. For the limit, check ChatGPT ->
      Settings -> Usage, or try later.

  VPN
      Turning a VPN on or off while NspireAI runs can break the link for
      about 20 seconds; NspireAI reconnects by itself.

  Anything else
      NspireAI -> Log -> Copy diagnostics, and open an issue on the project's GitHub page and paste the diagnostics.


REMOVING IT
-----------

  1. Close nspire_ai on the calculator (Esc), then tray icon -> Quit.
  2. Delete the NspireAI folder and the NspireAI shortcuts (desktop and
     Start menu).
  3. Delete %APPDATA%\NspireAI (paste that into the File Explorer
     address bar). It holds your chats, context packs and the ChatGPT sign-in.


SAFETY
------

Ndless is a jailbreak. The NspireAI page can freeze the calculator. If it
freezes, use the reset button on the back, then reinstall Ndless (steps above).
Never use NspireAI in exams or where calculators are restricted.
Press-to-Test disables Ndless. Do not update the calculator OS past 6.4.0.74.
There is no warranty; see GPL-3.0 sections 15-16 in LICENSE.


PRIVACY
-------

Your questions, recent history, system/extra instructions and selected context
pack text are sent to the model service under your own account. Optional web
tools send queries to search providers and fetch public pages; turn them off
with menu 7 or NSPIREAI_WEB=0. Chats, context packs, credentials and logs are
saved in %APPDATA%\NspireAI. Logs can include sensitive errors and URLs;
review them before sharing. For request details, controls and deletion:
See PRIVACY.md next to NspireAI.exe, or:
https://github.com/InxlingGamer/NspireAI
See REMOVING IT above to delete local data.


LICENSES
--------

NspireAI is free software under GPL-3.0. LICENSE, NOTICE.md and
THIRD-PARTY-LICENSES.txt are next to NspireAI.exe. Settings -> About -> Licenses
opens the third-party notices; Source code opens the public fork.
Original NspireAI: TypeThe0ry/NspireAI. Ndless has its own license in
calculator\ndless\LICENSE-MPL-1.1.html. No TI NavNet files or TI Java runtime are included.
NspireAI is not affiliated with or endorsed by Texas Instruments or OpenAI.
