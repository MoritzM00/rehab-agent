# Share command and session rules across interfaces

For [#90](https://github.com/MoritzM00/rehab-agent/issues/90), both interfaces import session helpers and slash-command rules from `rehab_agent.application`. The catalog describes commands. Each interface still chooses which commands to expose, how to run them and how to render results. For example, only the terminal offers `/quit`.

Importing CLI modules in the web server also initializes the CLI package and couples HTTP behavior to terminal presentation. Copying the helpers would allow name validation and collision handling to drift. The shared modules avoid both problems. Compatibility imports preserve existing CLI callers.

Keep path validation strict in the web adapter. A URL must refer to the supplied session, while a user creating a session can supply a name that needs normalization.
