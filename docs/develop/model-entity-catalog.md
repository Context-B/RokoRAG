# Model and Entity Catalog

This deliverable is a short pointer only. The source of truth is:

- the complete ordered `deployment/sql/migrations/<service>/` migration chain for database entities
- `app/models/entities.py` for the subset represented by Python domain models;
  version/rebuild/search persistence is also implemented by service SQL

Keep the table and model names aligned, but avoid duplicating the field-by-field definitions here.

Current indexing persistence includes bulk jobs, scan observations/checkpoints,
message-result receipts, file retry state, schedules, progress projections,
documents, version membership, durable chunks, rebuild jobs and cursors. Search
acceleration adds `search_index_jobs`, `search_timings` and `search_acceleration_settings`. RabbitMQ owns queued execution. Historical migrations may
create tables later removed; the first migration alone is not the current schema.
