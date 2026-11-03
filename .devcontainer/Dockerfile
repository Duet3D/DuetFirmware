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
        cmake-curses-gui \
        clang-tidy \
        python3 \
        python3-argcomplete \
        pipx \
        libmagic1 \
    && rm -rf /var/lib/apt/lists/* \
    && ln -s /usr/bin/python3 /usr/local/bin/python \
    && ln -s /usr/bin/python3 /usr/local/bin/py \
    && PIPX_HOME=/opt/pipx PIPX_BIN_DIR=/usr/local/bin pipx install 'pyright[nodejs]'

# ScanCode Toolkit finds the licences that scripts/licences.py keeps in sbom/licences.json. It
# needs libmagic, and pluggy before 1.6, which no longer loads its plugins. A new version of ScanCode
# can find other things: run scripts/licences.py --update after changing it.
ENV SCANCODE_VERSION="32.5.0"

RUN PIPX_HOME=/opt/pipx PIPX_BIN_DIR=/usr/local/bin pipx install "scancode-toolkit-mini==${SCANCODE_VERSION}" \
    && PIPX_HOME=/opt/pipx pipx runpip scancode-toolkit-mini install 'pluggy<1.6'

# licomp-toolkit tells scripts/licences.py whether the licences of the code in an image are
# compatible with the image's, from the compatibility data of OSADL and Reclicense
ENV LICOMP_TOOLKIT_VERSION="0.6.3"

RUN PIPX_HOME=/opt/pipx PIPX_BIN_DIR=/usr/local/bin pipx install "licomp-toolkit==${LICOMP_TOOLKIT_VERSION}"

# cyclonedx-cli validates the SBOMs that scripts/sbom.py writes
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
