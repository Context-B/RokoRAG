# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

FROM ghcr.io/amacneil/dbmate@sha256:e55099476e99559509846f44505d92c92d4861e699de9546a852320a7f667e0d AS dbmate

FROM python:3.13-alpine@sha256:540c7d91f98ff6880174c40e99067bf5941eb54d818a7a5e094d188b196a934d

COPY --from=dbmate /usr/local/bin/dbmate /usr/local/bin/dbmate

COPY sql /sql
COPY dbmate/run_dbmate.py /usr/local/bin/run_dbmate.py

ENTRYPOINT ["python3", "/usr/local/bin/run_dbmate.py"]
