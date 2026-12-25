"""core/ — pure root package (config rules, provider abstractions).

Zero Flask / openai / tavily / app imports by design: the dependency
direction keeps core/ importable by tests, controllers, JobRunner and
create_app alike without cycles (see docs/architecture.md).
"""
