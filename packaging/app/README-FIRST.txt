NspireAI - read me first
========================

NspireAI lets you chat with ChatGPT from the TI-Nspire CX II CAS calculator
through its USB cable. The PC does the talking to ChatGPT; the calculator
shows the chat. Everything is in one program: NspireAI.exe.

You need:
  - this folder (NspireAI-<version>), on the PC
  - TI-Nspire CX CAS Student Software installed (for its USB driver)
  - an internet connection, the calculator and its USB cable
  - a ChatGPT account on an eligible plan (Plus verified)
No Python and no Setup are needed any more.


INSTALL (once per version)
--------------------------

1. If an older NspireAI is running: close nspire_ai on the calculator
   (Esc), then stop it (NspireAI Stop shortcut, or Stop in the old app).
2. Copy the NspireAI-<version>.zip to the PC. Right-click it -> Extract
   All... -> change the folder to C:\NspireAI and click Extract. You get
   C:\NspireAI\NspireAI-<version> (each version in its own folder).
   Do not run it from inside the zip.
3. Open that folder and double-click NspireAI.exe.
   Windows may say "Windows protected your PC" the first time (the app
   is not signed): click "More info", then "Run anyway".
4. NspireAI adds itself to the Start menu and the desktop, and removes
   the old NspireAI Start / Stop / Status shortcuts. Your chats, context packs
   and ChatGPT sign-in (in %APPDATA%\NspireAI) are kept.
5. Not signed in yet? Home -> ChatGPT -> Sign in. Your browser opens;
   sign in with your ChatGPT Plus account and allow access.

TI-Nspire CX CAS Student Software: if it is not installed, download it
from education.ti.com, install it, open it once with the calculator
plugged in, then close it. It must be CLOSED whenever NspireAI runs.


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
