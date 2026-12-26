# Separate evaluation subjects and use Pydantic Evals for Coach trials

The Coach needs a frozen library, the Researcher needs controlled search results, and knowledge checks need an article and its evidence boundaries. Each subject owns its inputs and checks. The Researcher can pass a generated article to the same knowledge checks that run independently.

Use Pydantic Evals as a development dependency for Coach datasets and tool-use evaluators. One case represents a complete conversation and repeat. Keep repeat IDs explicit for private artifact joins. Serialize execution because all trials spend the same inference budget. Dataset inputs contain only case IDs and repeat numbers. Keep raw text inside the disposable session or opt-in local review files.

The previous loop was shorter but coupled tool grading to session lifetime. The dataset lets evaluators inspect sanitized events after teardown. Keep domain checks requiring SQLite in the session and retain the existing review and comparison format. DeepEval's generic tool matching would still need custom logic for denied calls, persistence and activation. The single-article check and deterministic retrieval benchmark need no model judge or dataset runner.
