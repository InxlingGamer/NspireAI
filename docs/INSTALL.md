# Install NspireAI on Windows

## Install TI Student Software

1. Download and install TI-Nspire CX or CX CAS Student Software. Use a license or the free trial. NspireAI uses the USB driver and connection software from this install. [Texas Instruments downloads](https://education.ti.com/en/products/computer-software/ti-nspire-cx-cas-student-sw)
2. Plug in your calculator, turn it on and open Student Software once. Close it before using NspireAI.
3. Decline any offer to update the calculator OS. Check the [supported models and OS versions](../README.md#calculator-support) first.

## Connect the calculator

1. Connect one TI-Nspire CX II CAS to your PC with a USB data cable. Turn on the calculator.
2. Close NspireAI on the calculator if it is open. Press **Esc** again if it only hides a menu or suggestions.
3. Close Student Software. Leave the calculator connected and open the Windows app.

## Get the Windows app

1. If an older bridge is running, close the calculator page first. Then stop the bridge.
2. Download `NspireAI-2.1.0.zip` from the project's release page. Right-click the ZIP, choose **Extract All**, then open the extracted `NspireAI-2.1.0` folder. [NspireAI releases](https://github.com/InxlingGamer/NspireAI/releases)
3. Open `NspireAI.exe`. The app is unsigned. If Windows shows **Windows protected your PC**, choose **More info → Run anyway** after checking that you downloaded the ZIP from the project's release page.
4. On **Home**, follow **Get set up**. The app keeps existing chats, context packs and sign-in data when you switch to a new copy of the program.

The ZIP includes Python. Open the app directly from the extracted folder.

![NspireAI Home with the Get set up checklist](images/light-home-setup-first-run.png)

## Install Ndless

Ndless lets the calculator run NspireAI. The release includes stock Ndless files. Never update your calculator past the OS Ndless supports. NspireAI supports OS 6.4.0.74 on the CX II CAS. OS 6.2.0.333 is untested with this release. [Ndless](https://ndless.me/)

First [copy the files to the calculator](#copy-nspireai-to-the-calculator), then run the Ndless installer on the calculator.

1. Open **Home → My Documents → ndless**.
2. Open `ndless_installer_4.5.5-6.2.0-6.4.0`.
3. Press a letter key when asked. Wait for **Ndless successfully installed!**.

## Copy NspireAI to the calculator

1. Close the NspireAI page on the calculator. Stop the bridge if it is running and close Student Software.
2. On **Home**, click **Check calculator**. Review the model, OS and file status.
3. Click **Install on calculator** and confirm. If the calculator shows **Document Sent**, press **OK** each time so the check can continue.
4. Wait for **Calculator files are ready.** [Run the Ndless installer](#install-ndless) if you have not activated Ndless yet.

### Copy files with Student Software

1. Close the calculator page, then stop NspireAI on the PC. Check that your model and OS are supported. Use the files from the release ZIP.
2. With the calculator connected, open Student Software. In the **Documents** workspace, open **Content Explorer → Connected Handhelds**.
3. Copy `calculator/nspire_ai.tns` to **My Documents** on the calculator. Copy the `.tns` files from `calculator/ndless/` into a folder called `ndless` in **My Documents**.
4. Close Student Software. [Run the Ndless installer](#install-ndless).

## Sign in

- For ChatGPT, click **Continue with ChatGPT** on **Home** and finish in your browser. Allow plan usage when asked. Plus has been tested. OpenAI determines account eligibility. [ChatGPT sign-in details](chatgpt-sign-in.md)
- For an API key, turn on **Use an OpenAI API key instead of ChatGPT sign-in** in **Settings → Advanced**, enter your key and click **Save**. Windows protects the saved key for your Windows account. OpenAI bills API use separately.

![NspireAI Settings in dark mode](images/dark-settings-signedout.png)

## Everyday use

1. Plug in the calculator and make sure Student Software is closed.
2. Open NspireAI and click **Start**. Wait for **Ready for the calculator**. To start it automatically next time, enable **Start the bridge when NspireAI opens** in **Settings**.
3. On the calculator, open **Home → My Documents → nspire_ai**. Type a question and press **Enter**.
4. Close the calculator page with **Esc** before stopping the bridge or copying files. If the bridge is running, closing the Windows app window leaves the bridge in the tray. Use **Stop** on **Home** or **Quit** in the tray menu to stop it.

## Reset and recovery

If the calculator freezes, press the small reset button on the back with a paperclip. Wait for it to restart. A reset turns off Ndless. Open **Home → My Documents → ndless**, run `ndless_installer_4.5.5-6.2.0-6.4.0` again, then reopen `nspire_ai`. If the files are missing, [copy them back](#copy-nspireai-to-the-calculator).

## Uninstall

1. Close the calculator page with **Esc**. To disconnect your ChatGPT account, use **Sign out** in **Settings**. Then choose **Quit** in the tray menu.
2. Delete the extracted app folder and its desktop and Start menu shortcuts.
3. To erase local chats, context packs, sign-in data, saved keys, settings and logs, delete `%APPDATA%\NspireAI`. Paste that path into File Explorer to find it. If you set `NSPIREAI_HOME`, use that folder instead. [Privacy and data removal](PRIVACY.md)
4. Delete `nspire_ai` from **My Documents** on the calculator. If you want to remove Ndless too, reset the calculator and remove the `ndless` folder. Keep it if you use it for other apps.

[Using NspireAI](USING.md) · [Troubleshooting](TROUBLESHOOTING.md)
