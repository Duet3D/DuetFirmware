FROM mcr.microsoft.com/devcontainers/cpp:2-ubuntu24.04

ENV ARM_GNU_TOOLCHAIN_VERSION="15.2.rel1"
ENV ARM_GNU_TOOLCHAIN_DIR="/opt/arm-gnu-toolchain-${ARM_GNU_TOOLCHAIN_VERSION}"
ENV PATH="${ARM_GNU_TOOLCHAIN_DIR}/bin:${PATH}"

COPY ./install-arm-gcc.sh /tmp/

RUN apt-get update \
    && export DEBIAN_FRONTEND=noninteractive \
    && apt-get -y install --no-install-recommends \
        ca-certificates \
        curl \
        default-jre \
        tar \
        xz-utils \
        bear \
        ccache \
        clang-tidy \
        python3 \
        pipx \
    && rm -rf /var/lib/apt/lists/* \
    && ln -s /usr/bin/python3 /usr/local/bin/python \
    && ln -s /usr/bin/python3 /usr/local/bin/py \
    && PIPX_HOME=/opt/pipx PIPX_BIN_DIR=/usr/local/bin pipx install 'pyright[nodejs]'

# cyclonedx-cli validates the SBOMs that scripts/build.py sbom writes
ENV CYCLONEDX_CLI_VERSION="0.33.1"

RUN case "$(dpkg --print-architecture)" in \
        amd64) cyclonedx_arch="x64" ;; \
        arm64) cyclonedx_arch="arm64" ;; \
        *) echo "Unsupported architecture" >&2; exit 1 ;; \
    esac \
    && curl -fsSL "https://github.com/CycloneDX/cyclonedx-cli/releases/download/v${CYCLONEDX_CLI_VERSION}/cyclonedx-linux-${cyclonedx_arch}" \
        -o /usr/local/bin/cyclonedx \
    && chmod +x /usr/local/bin/cyclonedx

RUN echo "Installing ARM GNU Toolchain version ${ARM_GNU_TOOLCHAIN_VERSION}..." \
    && chmod +x /tmp/install-arm-gcc.sh \
    && /tmp/install-arm-gcc.sh \
    && rm -f /tmp/install-arm-gcc.sh
