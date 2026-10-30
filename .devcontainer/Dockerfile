FROM mcr.microsoft.com/devcontainers/cpp:2-ubuntu24.04

ENV ARM_GNU_TOOLCHAIN_VERSION="15.2.rel1"
ENV ARM_GNU_TOOLCHAIN_DIR="/opt/arm-gnu-toolchain-${ARM_GNU_TOOLCHAIN_VERSION}"
ENV PATH="${ARM_GNU_TOOLCHAIN_DIR}/bin:${PATH}"
ENV RENODE_VERSION="1.17.0"

COPY ./install-arm-gcc.sh ./install-renode.sh /tmp/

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
        pipx \
        dosfstools \
        mtools \
        python3-pytest \
        python3-pyelftools \
    && rm -rf /var/lib/apt/lists/* \
    && ln -s /usr/bin/python3 /usr/local/bin/python \
    && ln -s /usr/bin/python3 /usr/local/bin/py \
    && PIPX_HOME=/opt/pipx PIPX_BIN_DIR=/usr/local/bin pipx install 'pyright[nodejs]'

RUN echo "Installing ARM GNU Toolchain version ${ARM_GNU_TOOLCHAIN_VERSION}..." \
    && chmod +x /tmp/install-arm-gcc.sh \
    && /tmp/install-arm-gcc.sh \
    && rm -f /tmp/install-arm-gcc.sh

RUN echo "Installing Renode version ${RENODE_VERSION}..." \
    && chmod +x /tmp/install-renode.sh \
    && /tmp/install-renode.sh \
    && rm -f /tmp/install-renode.sh
