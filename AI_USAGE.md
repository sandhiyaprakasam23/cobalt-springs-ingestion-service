# AI Usage Disclosure

- **AI tools used:** Google Antigravity and ChatGPT.
- **How AI assisted:** Project generation, architecture scaffolding, FastAPI/SQLAlchemy/Alembic code creation, debugging, testing guidance, Docker/Render configuration, and documentation drafting. The project code was AI-assisted; I did not independently write every module from scratch.
- **Issue detected and corrected:** The initial SQLAlchemy upsert helper passed `constraint=...` unconditionally to `on_conflict_do_update`, which is unsupported on SQLite. Running `python -m pytest -v` immediately caught `TypeError: Insert.on_conflict_do_update() got an unexpected keyword argument 'constraint'` (10/12 tests failed). It was fixed with dialect-specific handling (`constraint` for PostgreSQL, `index_elements` for SQLite).
- **My role:** I supplied the source files, directed requirements and pre-deployment auditing, and reviewed the implementation and test results with AI assistance.
