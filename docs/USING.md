# Use NspireAI

Start the bridge on your PC, then open **Home → My Documents → nspire_ai** on the calculator. Keep the USB cable connected.

## Calculator keys

![The Keys help screen on the calculator](images/calculator-help.png)

| Key | What it does |
| --- | --- |
| **Enter** | Send your question. |
| **Del** | Erase the character to the left of the cursor. With an empty input line, clear a selected quick command. |
| **Esc** | Close a menu, cancel a tapped modifier or hide the current suggestions. Press it again from the normal input screen to close the page. |
| **Left / Right** | Move the cursor. |
| **Up / Down** | Scroll the chat. |
| **Tab / Shift+Tab** | Scroll up or down, respectively. |
| **Menu** | Open quick commands and Help. |
| **Cat** | Open **Chats**. |
| **Var** | Cycle through reasoning effort settings. |
| **Doc** | Turn word suggestions on or off. |

Type using the letters marked on the keys. Tap **Ctrl** or **Shift** and then the next key, or hold the modifier while pressing the key. **Shift** with a letter types a capital. **Ctrl+=** opens the inequality picker. Use **Menu → 9 Help**, then **0**, for the math and symbol shortcuts.

## Menus

![The Menu on the calculator](images/calculator-menu.png)

Press **Menu**, then the number next to an item. The default menu has **1 Math**, **2 Language**, **3 Code**, **4 Study** and **5 LaTeX**. Some items insert text. Others select a prompt that is applied when you press **Enter**. **7** toggles web search when available, **8** opens chats and **9** opens Help. Press **Esc** to close a menu.

## Chats

Press **Cat** or **Menu → 8**. Press the number beside a chat to switch to it. Press **8** for more chats when shown, **9** for a new chat, or **0** to delete the current chat. Deleting takes effect right away. The PC saves your chats.

## Context packs

1. In the Windows app, open **Context → Add context pack…**. Name the pack and select PDF, text or Markdown files.
2. On the calculator, press **Cat**, then **C** for **New chat with context**.
3. Press the number beside a pack to start a chat using it. Press **9** for more packs when shown, or **0** to go back to Chats.

Each question in that chat sends the pack's extracted text again. Figures and images are skipped. A **cut** label means some text was left out. Large packs can take longer and use more of your plan or API budget. [Privacy details](PRIVACY.md)

![Context packs with example data in dark mode](images/dark-context-cache-limit.png)

## Word suggestions

Type at least two letters of a word. With suggestions on, a numbered list can appear above the input line. Press the number beside a word to insert it. Press **Esc** to hide suggestions for the current word, or **Doc** to switch suggestions off. The title bar marks whether suggestions are on.

## Reasoning effort

![An answer with thinking set to high (th:high in the title bar)](images/calculator-photosynthesis.png)

Press **Var** to cycle **off → low → high → max**. The title bar shows the current choice after `th:`. For ChatGPT sign-in, **off** uses the PC's **Reasoning** setting and **max** is sent as **high**. Model support can vary. A higher setting can take longer. The desktop API key mode uses the model's default reasoning.

## Long answers

Answers can be longer than the screen. Use the arrow keys to scroll through the chat.

![The start of a word problem and its working](images/calculator-word-problem-question.png)

## Web search

With ChatGPT sign-in, use **Menu → 7** on the calculator while the bridge is running. When the bridge is stopped, use **Web search** in Windows **Settings**. The menu shows whether search is on or off. With search on, the model can search the web or fetch public pages if needed. With search off, the next request uses the chat and any selected pack without web tools. Web tools are unavailable in the desktop API key mode. [Privacy details](PRIVACY.md)

## Closing when idle

The page closes itself after 20 minutes without a key press or a pending answer. A minute before, it shows **Idle: closing in 1 minute**. Press any key to keep it open. Your chats stay on the PC, so open `nspire_ai` again to continue. The calculator can freeze when the page stays open and idle for about an hour, so close the page with **Esc** when you are done.

## Title bar

The left side shows the chat number and title once the bridge loads the chat.
It also shows tapped **Ctrl** or **Shift** when a modifier is waiting for the next key.

| State | Meaning |
| --- | --- |
| `offline` | The page has not linked to the bridge, or it has heard nothing from the host for six seconds. |
| `linked` | The bridge is responding and the page is ready. |
| `thinking` | The page is waiting for a reply. |

If the page stays offline, check [Troubleshooting](TROUBLESHOOTING.md#calculator-says-offline).
