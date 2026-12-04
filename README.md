# NspireAI

Chat with AI from your TI-Nspire CX II CAS over USB using the NspireAI Windows app.

<!-- TODO: photo -->
<!-- ![NspireAI running on a TI-Nspire CX II CAS](docs/images/calculator.jpg) -->

**Beta · Windows 10/11 · TI-Nspire CX II CAS**

## What you need

- A Windows PC with internet access and TI-Nspire CX or CX CAS Student Software, licensed or in its trial period.
- A TI-Nspire CX II CAS, a USB data cable, and Ndless for your calculator OS.
- A ChatGPT account with an eligible plan (Plus has been tested) or an OpenAI API key. OpenAI bills API use separately.

## Quick start

1. [Install TI Student Software](docs/INSTALL.md#install-ti-student-software). Open it once with the calculator plugged in, then close it.
2. [Connect the calculator](docs/INSTALL.md#connect-the-calculator) and [extract and open the Windows app](docs/INSTALL.md#get-the-windows-app).
3. [Install Ndless and copy NspireAI to the calculator](docs/INSTALL.md#install-ndless).
4. [Sign in](docs/INSTALL.md#sign-in) with ChatGPT or save an API key in Settings.
5. [Start the bridge](docs/INSTALL.md#everyday-use), then open **Home → My Documents → nspire_ai** on the calculator.

## Features

![A word problem worked out with rendered math on the calculator](docs/images/calculator-word-problem.png)
![A short history answer on the calculator](docs/images/calculator-history.png)

- Rendered math in replies and a math preview as you type.
- English word suggestions on the calculator.
- Multiple chats saved on your PC. Add a context pack to a chat to ask about your notes.
- A web search toggle on the calculator and in Windows Settings when using ChatGPT sign-in.
- A desktop app that can keep the bridge running in the Windows tray.
- Sign in with an eligible ChatGPT plan or use your own OpenAI API key.

## Calculator support

| Model | Calculator OS | Status |
| --- | --- | --- |
| TI-Nspire CX II CAS | 6.4.0.74 | Supported |
| TI-Nspire CX II CAS | 6.2.0.333 | Untested with this OS |
| Other models or OS versions | Any other combination | Unsupported |

Don't update the calculator OS past 6.4.0.74: [Ndless](https://ndless.me/) doesn't support newer versions, and TI doesn't let you go back.

## How it works

The calculator sends your input to the PC. The bridge sends the request over the internet and renders the reply for the calculator.

```mermaid
flowchart LR
    page["Calculator page"] <--> usb["USB / NavNet service 0x5001"]
    usb <--> java["Java helper using TI's navnet.jar"]
    java <--> bridge["Python bridge"]
    bridge <--> service["ChatGPT / OpenAI"]
```

## Safety and disclaimer

Ndless is a jailbreak. The page can freeze the calculator. See [reset and recovery](docs/INSTALL.md#reset-and-recovery). Never use NspireAI in exams or anywhere the rules restrict calculator use. Press-to-Test disables Ndless. This project is independent of Texas Instruments and OpenAI. The software comes with no warranty.

See [SECURITY.md](SECURITY.md) for private vulnerability reporting.

## Privacy

The model service receives your question, recent chat messages, instructions and any selected context pack text. Optional web tools send queries to search providers and fetch public pages. Chats and credentials are stored on your PC. [Privacy details](docs/PRIVACY.md)

## Guides

- [Install](docs/INSTALL.md) · [Use the calculator page](docs/USING.md) · [Troubleshoot](docs/TROUBLESHOOTING.md) · [ChatGPT sign-in](docs/chatgpt-sign-in.md)
- [Build on Windows](docs/BUILDING.md) · [Contribute](CONTRIBUTING.md) · [Developer notes and test evidence](docs/dev/README.md)
- [Changelog](CHANGELOG.md)

## Credits

Based on the original NspireAI by TypeThe0ry. Ndless makes the calculator page possible. See the project notices for library credits and the release's `THIRD-PARTY-LICENSES.txt` for the bundled license texts. [Original NspireAI](https://github.com/TypeThe0ry/NspireAI) · [Ndless](https://ndless.me/) · [Notices](NOTICE.md)

## License

NspireAI is free software under the GNU General Public License, version 3. Bundled components retain their own licenses. [GPL-3.0](LICENSE) · [Third-party notices](NOTICE.md)
