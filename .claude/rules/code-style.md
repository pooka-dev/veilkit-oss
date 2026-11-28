# Code Style

- Review the existing structure, public interfaces, and dependency direction in the affected code. Follow the language and repository conventions for naming, formatting, and error handling.
- Keep comments to a minimum. Use short comments for design rationale, constraints, compatibility exceptions, or tool directives that the code cannot convey. Remove comments that repeat the code's behavior.
- Change behavior at its normal entry points. Check compatibility for existing callers, configuration values, and persisted data. When a contract must change, identify affected callers and how they can migrate.
- Validate formats and handle errors at input and output boundaries. For changes that can fail partway through, verify transaction handling, cleanup, and the result after a retry.
- Reuse implementations and testing tools that fit the repository. Limit dependencies, configuration changes, and refactoring to the task's scope.
- Verify the affected scope with the project's configured formatter, linter, type checker, and build tools.
