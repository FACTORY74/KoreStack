# KoreDirect

Open **Direct** from the suite top bar or the KoreDirect service card. The default URL is [http://127.0.0.1:29621/ui](http://127.0.0.1:29621/ui). To launch only the two required services from the repository root, run `python main.py --services korellm,koredirect`.

- **LLM** sends the text exactly as entered in a single user message and streams the response.
- **Decision** sends the input as state. Enter a yes/no question to get a probability, or select **Questions as JSON** for named System One questions. The configured provider must support decisions.
- **Ctrl+Enter** or **Cmd+Enter** runs the current input. **Copy** copies the output as plain text.
- Drag the divider to resize the panels. Double-click to reset. Each **Wrap** button controls its own pane. The browser saves the layout and wrap settings.

For example, try the input `My invoice shows the same charge twice.` with **Questions as JSON** enabled.

```json
{
  "team": {
    "type": "choice",
    "instructions": "Which team should handle this?",
    "criteria": {
      "billing": "Payments and refunds",
      "technical": "Software faults"
    }
  }
}
```

KoreDirect sends one request to KoreLLM per run. It creates no chat session, adds no system prompt or tools, and saves no prompt history. KoreLLM's normal inference logging still applies. Change models in KoreLLM and use **Refresh** to update the displayed names.
