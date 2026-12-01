NspireAI for the laptop - read me first
=======================================

This lets you chat with ChatGPT from the TI-Nspire CX II CAS calculator
through the USB cable. The laptop does the talking to ChatGPT; the
calculator shows the chat.

You need:
  - this folder (NspireAI-laptop), on the laptop
  - an internet connection
  - the calculator and its USB cable
  - your ChatGPT Plus login


PART 1 - ONE-TIME SETUP
-----------------------

1. Put the zip on the laptop
   - Copy the NspireAI-laptop-....zip file to the laptop (USB stick,
     Google Drive, email to yourself - any way works).
   - Right-click the zip -> Properties. If there is an "Unblock" box at the
     bottom, tick it and click OK.
   - Right-click the zip -> Extract All... -> extract it somewhere that
     will stay put, for example C:\NspireAI or your Documents folder.
     Do not run anything from inside the zip without extracting it.
   - Do not move the extracted folder later (the desktop shortcuts point
     to it). If you do move it, just run Setup again.

2. TI-Nspire CX CAS Student Software
   The laptop needs TI's software installed (it brings the USB driver and
   the parts NspireAI uses to talk to the calculator). You do not need to
   keep it open - in fact it must be CLOSED whenever NspireAI runs.
   - If it is already installed: open it once, then close it, and go on.
   - If not: download "TI-Nspire CX CAS Student Software" from
     education.ti.com, install it, open it once (plug in the calculator
     so Windows sets up the driver), then close it completely.

3. Run Setup
   - Open the extracted NspireAI-laptop folder and double-click Setup.cmd.
   - If Windows says "Windows protected your PC": click "More info", then
     "Run anyway".
   - Setup checks everything and prints [OK] or [!!] for each step.
     If it asks to install Python, type Y and press Enter.
     The first run downloads a few hundred MB and can take several minutes.
   - When it gets to ChatGPT, your web browser opens. Sign in with your
     ChatGPT Plus account and allow access. Then go back to the Setup
     window.
   - At the end it says what is ready, and three shortcuts appear on your
     desktop: NspireAI Start, NspireAI Stop, NspireAI Status.
   - If a step shows [!!], read what it says, fix that, and run Setup
     again. Running it again is always safe.
   - Setup keeps a log in %APPDATA%\NspireAI\setup.log (send it to Claude
     if something goes wrong).


PART 2 - EVERY DAY
------------------

1. Plug the calculator into the laptop. Make sure TI-Nspire Student
   Software is closed.
2. Double-click "NspireAI Start" on the desktop. Wait until it says
   "Bridge running". (If it says it is waiting for the calculator, plug it
   in or try another USB port.) The window can then be closed; NspireAI
   keeps running in the background.
3. On the calculator: Home -> My Documents -> nspire_ai.
4. Type your question and send it. To start a fresh chat, use the page's
   menu -> New chat.
5. Press Esc on the calculator to close NspireAI.
6. When you are done for the day you may double-click "NspireAI Stop".
   It refuses while the calculator page is open: press Esc on the
   calculator first. (Leaving it running is fine too; it stops when you
   shut down the laptop.)

"NspireAI Status" shows whether ChatGPT is signed in, whether NspireAI is
running, and whether the calculator page is open. Press L there to open
the log.


Course packs
------------

Make a folder per course in %APPDATA%\NspireAI\context\, for example
%APPDATA%\NspireAI\context\Physics\, and copy the course's PDFs into it.
On the calculator: cat, then c, then the course number. This makes a new
chat; the title bar shows the course.

Each question sends the course text too (~15k tokens for 5 lectures):
answers take a few seconds longer and use more of your ChatGPT plan.
Figures are not sent, only text.

Optional check, from the extracted NspireAI-laptop folder:
  app\bridge\.venv\Scripts\python.exe app\scripts\coursepacks.py list


PART 3 - IF THE CALCULATOR IS RESET (Ndless)
--------------------------------------------

Ndless (what lets the calculator run nspire_ai) is not permanent: after a
reset, or if the battery runs flat, you must reinstall it. Your files stay.

  1. If the calculator is frozen: push the small reset button on the back
     with a paperclip. Wait for it to restart.
  2. Home -> My Documents -> open the folder "ndless".
  3. Open "ndless_installer_4.5.5-6.2.0-6.4.0".
  4. Press any letter key when asked, until you see
     "Ndless successfully installed!".
  5. Now open nspire_ai again as usual.

If opening nspire_ai shows "NavNet busy: reset the handheld if this
persists", do the reset above (steps 1-4).

If nspire_ai or the ndless folder is missing from the calculator, copy it
back from this folder:
  - calculator\nspire_ai.tns           -> My Documents on the calculator
  - calculator\ndless\*.tns            -> a folder named "ndless" in
                                          My Documents on the calculator
  How: first double-click "NspireAI Stop" (with nspire_ai closed on the
  calculator). Open TI-Nspire Student Software with the calculator
  plugged in, go to the Documents workspace, open the Content Explorer,
  find the connected calculator under "Connected Handhelds", and drag the
  files onto it. Then close Student Software completely before starting
  NspireAI again.


PROBLEMS
--------

  "Close TI-Nspire Student Software first"
      Close it (check the taskbar), then start again.

  Start says it is waiting for the calculator
      Plug in the calculator (it must be turned on); try another USB port
      or cable.

  The calculator page says it is offline / not connected
      Double-click NspireAI Status. If it says "not running", double-click
      NspireAI Start. If it is running, close the page with Esc and open
      it again after about 20 seconds.

  ChatGPT says you are not signed in
      Run Setup.cmd again; it will open the sign-in page.

  ChatGPT says the usage limit is reached
      That is your ChatGPT plan's limit. Check ChatGPT -> Settings ->
      Usage, or try again later.

  VPN (ProtonVPN)
      Turning a VPN on or off while NspireAI runs can break the link for
      a few seconds; NspireAI restarts its connection by itself (about 20
      seconds). If it does not come back, close the page with Esc, then
      NspireAI Stop, then NspireAI Start.

  Anything else
      Double-click NspireAI Status, press L for the log, and send the end
      of it to Claude.


REMOVING IT
-----------

  1. Close nspire_ai on the calculator (Esc), then NspireAI Stop.
  2. Delete the three desktop shortcuts and the NspireAI-laptop folder.
  3. Delete the folder %APPDATA%\NspireAI (paste that into the File
     Explorer address bar). It holds your chats and the ChatGPT sign-in.
