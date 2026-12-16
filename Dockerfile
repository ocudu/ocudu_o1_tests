# SPDX-FileCopyrightText: Copyright (C) 2021-2026 Software Radio Systems Limited
# SPDX-FileCopyrightText: Copyright (C) 2026 OCUDU contributors
# SPDX-License-Identifier: BSD-3-Clause-Open-MPI

# The tests as a tool for other repositories, see "Run the tests from another repository" in README.md.
# Docker-in-Docker, because the tests start the components and the mocks with docker compose.
FROM docker:29.6.1-dind

RUN apk add --no-cache git python3

COPY . /opt/o1_tests
ENV PATH="/opt/o1_tests:${PATH}"

# The image has no git metadata, so its commit and those of its two submodules are recorded here
ARG O1_TESTS_PINNED_COMMIT
ARG NETCONF_PINNED_COMMIT
ARG O1_ADAPTER_PINNED_COMMIT
ENV O1_TESTS_PINNED_COMMIT=${O1_TESTS_PINNED_COMMIT} \
    NETCONF_PINNED_COMMIT=${NETCONF_PINNED_COMMIT} \
    O1_ADAPTER_PINNED_COMMIT=${O1_ADAPTER_PINNED_COMMIT}
