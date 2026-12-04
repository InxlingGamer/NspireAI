# Troubleshoot NspireAI

## NavNet busy

If the calculator says **NavNet busy: reset the handheld if this persists.**, close the page if you can. If the message persists, [reset the calculator and reinstall Ndless](INSTALL.md#reset-and-recovery).

## Calculator says offline

- If **Home** says **The bridge is stopped**, click **Start**.
- If it says **Waiting for the calculator**, turn on the calculator and check the USB cable. Try a different port or data cable.
- If it says **Reconnecting to the calculator…**, give the bridge time to reconnect. If it stays offline, close the page with **Esc**, wait about 20 seconds, then reopen it.
- If **Home** says **The calculator is not answering**, check the cable and the calculator screen. Close the page before stopping the bridge.

## Student Software is open

If you see **Close TI-Nspire Student Software first**, close the Student Software window and check the taskbar. Then try again. Student Software can hold the USB connection.

## The link drops when the PC VPN changes

Switching the VPN on or off can interrupt the TI connection. Leave the calculator and cable connected while the bridge retries. Close and reopen the page if it stays offline after the connection recovers.

## Usage limit reached

If **Home** says **Usage limit reached**, click **Manage usage** to review your plan or this app's limit in ChatGPT settings. Try again when usage is available. The calculator may show **ChatGPT usage limit reached. Manage usage in ChatGPT settings.** API billing and limits are handled separately by OpenAI.

## Windows SmartScreen

If Windows says **Windows protected your PC**, make sure the ZIP came from the project release page. For that ZIP, open the extracted folder and choose **More info → Run anyway**. [NspireAI releases](https://github.com/InxlingGamer/NspireAI/releases)

## Frozen calculator

Left open and idle for about an hour or more, the page can freeze the calculator. The page now closes itself after 20 minutes without use. Close it with **Esc** when you are done.

Press the reset button on the back. When the calculator restarts, open **Home → My Documents → ndless** and run `ndless_installer_4.5.5-6.2.0-6.4.0` again. See [reset and recovery](INSTALL.md#reset-and-recovery).

## Document Sent dialogs

Press **OK** on the calculator each time **Document Sent** appears during install. The app checks copied files. If it says **A copy was interrupted; use Install on calculator again.**, close the page, check the cable and try the install again.

## Older or unverified page

Never load an old or unverified `nspire_ai.tns`. If the app says **An older NspireAI is on the calculator; use Install on calculator**, close the calculator page and use the current app's copy of the file. See [install steps](INSTALL.md#copy-nspireai-to-the-calculator).

## Share diagnostics

In the Windows app, open **Log → Copy diagnostics**. Review and remove personal information, paths, credentials and private content before sharing any output. For crashes and other bugs, open an issue and include the app version, model, OS and what you were doing. Report security problems privately. [Issues](https://github.com/InxlingGamer/NspireAI/issues) · [Security policy](../SECURITY.md)
