<!--
SPDX-FileCopyrightText: Copyright (C) 2021-2026 Software Radio Systems Limited
SPDX-FileCopyrightText: Copyright (C) 2026 OCUDU contributors
SPDX-License-Identifier: BSD-3-Clause-Open-MPI
-->

OCUDU O1 Integration Tests
===

[![Pipeline](https://gitlab.com/ocudu/ocudu_elements/ocudu_oran_apps/ocudu_o1_tests/badges/main/pipeline.svg)](https://gitlab.com/ocudu/ocudu_elements/ocudu_oran_apps/ocudu_o1_tests/-/pipelines?scope=branches)
[![License](https://img.shields.io/badge/license-BSD--3--Clause--Open--MPI-blue)](https://spdx.org/licenses/BSD-3-Clause-Open-MPI.html)

# Checkout git submodules

This repository contains two git submodules which have to be initiated locally. They are in `/ocudu_elements` and point to the repos `ocudu_o1_adapter` and `ocudu_netconf` sitting in [OCUDU ORAN applications](https://gitlab.com/ocudu/ocudu_elements/ocudu_oran_apps).

To initiate them initially after cloning this repo, call `git submodule update --init --recursive`.

Thereafter, we need to explicitly keep the submodules up-to-date, even after running a local `git update` on this repo.
To do so, call `git submodule update --recursive`.

Usually they should point to the head of the two projects, but if you need them to point to another commit simply `cd` to the repo you want to change (e.g. `cd ocudu_elements/ocudu_o1_adapter`) and call `git fetch` followed by `git checkout <insert checkout hash>`. 

# Running self-contained integration tests manually

This launches the tests but keeps the containers running even after the test cases completed.

```bash
$ NETCONF_ARGS="--config gnb --enable-tls" docker compose --profile test up --build
```

Setting `NETCONF_ARGS="--config gnb --enable-tls"` turns on the TLS endpoint so the `test_netconf_over_tls_rfc_7589` case has a port to connect to. Without it, netconf starts SSH-only on `:830` and the TLS test times out.

This manual path only covers the `gnb` profile against the bundled netconf config. The other profiles (`cu`, `cucp`, `cuup`, `du`) and the per-profile custom XMLs under `tests/configs/<profile>/` require `run_tests.py` (see below), which sets `O1_ADAPTER_PROFILE`, `NETCONF_ARGS`, and `PYTEST_ADDOPTS` per iteration.

# Launch automated self-contained integration tests

`run_tests.py` takes a netconf profile and runs the matching `tests/test_o1_adapter_<profile>.py` suite; the `du` job also runs the O-RU client suites under `tests/configuration-management-tests/` and `tests/mplane-session-tests/` (listed in `run_tests.py`), which drive the adapter's M-plane client (`ru_config.RuConfig`) in-process against the mock RU, together with the resident M-plane session (`mplane_session.MplaneSession`), supervision loop (`ru_controller.supervise`) and NETCONF conversation capture (`rpc_log`) suites. For the `du` job `run_tests.py` also starts the mock RU with `--enable-callhome ocudu-o1-tests:4334`, so it dials the test container, and sets `MOCK_RU_CALLHOME_PORT` so the session suite accepts that call-home connection (RFC 8071) on its own listener and drives both session roles over it; without the variable the call-home check is skipped. The compose file also mounts the docker daemon socket into the test container and names the mock RU container (`MOCK_RU_CONTAINER`), so the suites that make the mock RU emit notifications (`sysrepocfg --notification` via `docker exec`) run in the job as well. Valid profiles are `gnb`, `cu`, `cucp`, `cuup`, and `du`.

```bash
$ ./run_tests.py <profile>
```

For each profile the suite runs once with the bundled config baked into the netconf image, then once per custom XML under `tests/configs/<profile>/`.

The O-RU client suites take their RU parameter profiles from `tests/configs/ru/*.yaml`: provisioning inputs (MAC addresses, VLAN, eAxC layout, carrier, timing) the tests hand to the client for its full-config runs against the mock RU, plus the DU-side values expected to derive from them. They are not netconf server configs — those are the per-profile XMLs under `tests/configs/<profile>/`.

By default `run_tests.py` reuses existing images. When iterating on the `ocudu_netconf` or `ocudu_o1_adapter` submodules locally, pass `--build` so the images are rebuilt from your checkouts first — otherwise stale images are reused silently (`o1_adapter` is pinned to `:latest`, and uncommitted netconf changes don't bump its SHA tag):

```bash
$ ./run_tests.py --build <profile>
```

CI omits `--build` and pulls the prebuilt netconf image by submodule SHA instead.

To inspect the JUnit XML reports after the run, set `O1_TEST_RESULTS_DIR` to a host path before invoking the script. Without it, results are written to a docker volume that gets wiped by the `down --volumes` between iterations.

```bash
$ mkdir -p log
$ O1_TEST_RESULTS_DIR=$PWD/log ./run_tests.py <profile>
```

After the run, `log/` contains, per iteration, the JUnit report `out_<profile>_<label>.xml` and the config the O1 adapter generated for that netconf config, saved as `config_<profile>_<label>.yaml`; it also holds the merged `out.xml`.

`run_tests.py` starts the netconf container with `--enable-tls`, exposing a NETCONF-over-TLS endpoint on port `6513` alongside the SSH endpoint on `830`. The certs land in a shared `netconf-tls-certs` named volume, which the test container mounts read-only and reads from to connect via mTLS. The volume is wiped between iterations by `docker compose down -v`.

See [`ocudu_elements/ocudu_netconf/README.md`](ocudu_elements/ocudu_netconf/README.md) for the netconf container's `--enable-tls` flag, the dual-mode cert dir behavior, and the `cert-to-name` mapping that turns a client cert's CN into the NETCONF username.


# Run the tests from another repository

The image `o1_integration` holds these tests, the mocks and the two submodules. A job of `ocudu_o1_adapter` or
`ocudu_netconf` runs it on its own checkout, also on merge requests from forks:

```yaml
o1 integration tests:
  extends: .docker compose # from .gitlab/ci-shared/docker.yml of ocudu/ocudu, starts the docker daemon
  image: registry.gitlab.com/ocudu/ocudu_elements/ocudu_oran_apps/ocudu_o1_tests/o1_integration:${O1_TESTS_VERSION}
  variables:
    O1_TESTS_VERSION: latest
    O1_ADAPTER_DIR: ${CI_PROJECT_DIR}
  script:
    - run_tests.py cuup
```

`O1_ADAPTER_DIR` and `NETCONF_DIR` are absolute paths to the checkout to test; a component without one comes from the
submodule in the image. With `NETCONF_DIR`, `NETCONF_IMAGE_REPO` names the registry repository that holds the netconf
image of that commit; compose builds the image if it is not there.

Each push to `main` publishes a version of the image, for example `20261216_3df9e6e7` (date and commit), and `latest` is
the newest one. To stay on a version, set `O1_TESTS_VERSION` in the job, or in the CI/CD settings of the project to change it
for all merge requests at once. Merge requests here publish the image tagged with the commit of their pipeline: the
merged-result commit, not the head of the branch. The log of the `o1_integration image` job shows it. Each run prints the
commits it tests.


# Seeding netconf from a gNB config

`tests/configuration-management-tests/test_seed_roundtrip.py` (part of the `du` job) converts each YAML config under
`tests/configs/seed/` with the adapter's `yaml_to_netconf.py` over the netconf profile's bundled config, checks that
the seed renders back to the same config with the adapter's templates (only the listed residual keys may be left
over), and starts the netconf image of the run with the seed as its `--custom-config`. The file name's prefix names
the profile (`gnb_`, `cu_`, `cucp_`, `cuup_`, `du_`); a new input needs its expected residual in the test's `CASES`.

# Checking ODL/SDNR YANG compatibility

OpenDaylight's YANG parser is stricter than libyang's, so the netconf server can boot clean and still lose whole subtrees when SDNR mounts it — which is how the 3GPP NRM tree went missing from ODLUX in July 2026. `run_yang_gate.py` catches that class of regression without booting the SMO:

```bash
$ ./run_yang_gate.py            # all profiles
$ ./run_yang_gate.py gnb du     # or just some
```

Per profile it starts only the netconf container, then has [`mocks/odl_yang_gate/`](mocks/odl_yang_gate/) read the module set the server advertises, fetch each source over `get-schema`, and rebuild it with the YangTools release the SDNC image ships. `yanglint` cannot replace this — it *is* libyang, so it cannot see where libyang and ODL disagree. See the docstring in [`odl_yang_gate.py`](mocks/odl_yang_gate/odl_yang_gate.py) for why, and for what the gate asserts.

Modules ODL rejects today are baselined with their reasons in [`known_failures.yaml`](mocks/odl_yang_gate/known_failures.yaml), which is also where the job points you when it goes red.

A real SDNR mount is still the ultimate oracle for what static parsing cannot see — deviations, ODLUX rendering. Bring the SMO up as described [below](#launch-all-together) for that.


# Launch OCUDU O1 containers standalone

```bash
docker compose -f docker-compose.yml --profile dev up
```

The netconf server will listen on `172.21.0.14:830` by default.

To bring the stack up with TLS enabled, pass `--enable-tls` in `NETCONF_ARGS`:

```bash
NETCONF_ARGS="--config gnb --enable-tls" docker compose -f docker-compose.yml --profile dev up
```

Both endpoints come up: SSH on `830`, TLS on `6513`. The netconf container provisions certs into the shared `netconf-tls-certs` named volume. See [`ocudu_elements/ocudu_netconf/README.md`](ocudu_elements/ocudu_netconf/README.md) for the self-sign vs. operator-provisioned modes and how to extract the client cert/key for an external NETCONF client.


# Launch minimal SMO standalone 

```bash
docker compose -f docker-compose.smo.yml --env-file smo.env up
```

By default the SMO web interface is available under http://172.21.0.100:8080. Login is `admin/admin`.
Note that it might take a while for the services to become ready and to login.


# Launch all together
```bash
docker compose -f docker-compose.smo.yml --env-file smo.env -f docker-compose.yml --profile dev up
```

When launching both docker yml's you can connect to the SMO web interface as described in the section [above](#launch-minimal-smo-standalone).
Then, to connect to the netconf server of the gNB, go to "Connect->Add Node" and add a new connection using the local IP, i.e. `172.21.0.14`. Credentials are `NETCONF_SSH_USERNAME`/`NETCONF_SSH_PASSWORD` from `smo.env` (`sdnr/sdnr`).

# Development / CI setup
The CI setup of this repository can be summarized in the following:
- Merge requests will be merged into `dev`
- Submodule pointers will be automatically updated in `dev`
- Changes in `dev` will be pushed to `main` on a successful nightly pipeline run
- Submodule pointers in `main` will always lead to a working reference combination of this repo, [OCUDU O1 Adapter](https://gitlab.com/ocudu/ocudu_elements/ocudu_oran_apps/ocudu_o1_adapter), and [OCUDU Netconf service](https://gitlab.com/ocudu/ocudu_elements/ocudu_oran_apps/ocudu_netconf)

## License

This project is licensed under the BSD 3-Clause Open MPI variant License – see the [LICENSE](./LICENSE) file for details.
Portions of this software may implement 3GPP specifications, which may be subject to additional licensing requirements.