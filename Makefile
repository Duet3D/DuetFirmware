# DuetFirmware Top-Level Makefile
# Builds RepRapFirmware (main boards) and Duet3Expansion (expansion/tool boards)
# against the shared libraries in lib/.
#
# Each board is a target ('make EXP1HCL').
# In VS Code, Makefile Tools picks the board as its build target and Release/Debug as its
# configuration, and the extension's dry run of that build provides IntelliSense for the board.

ROOT    := $(CURDIR)
LIB_DIR := $(ROOT)/lib
RRF_DIR := $(ROOT)/src/RepRapFirmware
D3E_DIR := $(ROOT)/src/Duet3Expansion

# Quiet build support - use V=1 for verbose output (passed through to the projects)
ifeq ($(V),1)
Q :=
else
Q := @
endif

# Board configurations are read from the project Makefiles so they track submodule updates
RRF_CONFIGS := $(shell sed -n 's/^CONFIGS[[:space:]]*:=//p' $(RRF_DIR)/Makefile)
D3E_CONFIGS := $(shell sed -n 's/^CONFIGS[[:space:]]*:=//p' $(D3E_DIR)/Makefile)
CONFIGS     := $(RRF_CONFIGS) $(D3E_CONFIGS)

# Use the toolchain on PATH (the devcontainer installs it there) unless CROSS_COMPILE is given
CROSS_COMPILE ?= $(patsubst %gcc,%,$(shell command -v arm-none-eabi-gcc))
ifeq ($(CROSS_COMPILE),)
$(error arm-none-eabi-gcc not found on PATH - install the ARM GNU toolchain or set CROSS_COMPILE)
endif

# The projects find their libraries at $(LIBRARIES_DIR)/<lib>, defaulting to alongside the project
SUBMAKE_VARS := LIBRARIES_DIR=$(LIB_DIR) CROSS_COMPILE=$(CROSS_COMPILE)

# $(call project_dir,<config>) - project directory that builds <config>
project_dir = $(if $(filter $(1),$(RRF_CONFIGS)),$(RRF_DIR),$(if $(filter $(1),$(D3E_CONFIGS)),$(D3E_DIR)))

# Both projects drive the same library builds, so only one project may build at a time
# (recursive makes still run their recipes in parallel)
.NOTPARALLEL:

.DEFAULT_GOAL := help

.PHONY: help
help:
	$(Q)echo ""
	$(Q)echo "DuetFirmware Build System"
	$(Q)echo "========================="
	$(Q)echo ""
	$(Q)echo "RepRapFirmware configurations:"
	$(Q)for c in $(RRF_CONFIGS); do echo "  $$c"; done
	$(Q)echo ""
	$(Q)echo "Duet3Expansion configurations:"
	$(Q)for c in $(D3E_CONFIGS); do echo "  $$c"; done
	$(Q)echo ""
	$(Q)echo "Targets:"
	$(Q)echo "  <config>            - Build a specific configuration"
	$(Q)echo "  rrf                 - Build all RepRapFirmware configurations"
	$(Q)echo "  d3e                 - Build all Duet3Expansion configurations"
	$(Q)echo "  all                 - Build everything (rrf + d3e)"
	$(Q)echo "  clean               - Clean all build outputs"
	$(Q)echo "  clean-all           - Clean all build outputs and libraries"
	$(Q)echo "  clean-<config>      - Clean a specific configuration"
	$(Q)echo ""
	$(Q)echo "Variables:"
	$(Q)echo "  CROSS_COMPILE       - Toolchain prefix (default: $(CROSS_COMPILE))"
	$(Q)echo "  V=1                 - Enable verbose build output"
	$(Q)echo "  DEBUG=1             - Build with debug symbols (-g3 -Og)"
	$(Q)echo ""
	$(Q)echo "Examples:"
	$(Q)echo "  make -j16 EXP1HCL                         # Build the 1HCL"
	$(Q)echo "  make -j16 Duet3_MB6HC DEBUG=1             # Build the 6HC with debug symbols"
	$(Q)echo ""

.PHONY: $(CONFIGS)
$(CONFIGS):
	$(Q)$(MAKE) -C $(call project_dir,$@) $(SUBMAKE_VARS) $@

.PHONY: rrf
rrf:
	$(Q)$(MAKE) -C $(RRF_DIR) $(SUBMAKE_VARS) all

.PHONY: d3e
d3e:
	$(Q)$(MAKE) -C $(D3E_DIR) $(SUBMAKE_VARS) all

.PHONY: all
all: rrf d3e

# Each configuration builds into a directory of the same name inside its project
# (removed directly because Duet3Expansion does not load board makefiles for clean-<config>)
.PHONY: $(addprefix clean-,$(CONFIGS))
$(addprefix clean-,$(CONFIGS)):
	$(Q)echo "  RM      $(patsubst clean-%,%,$@)"
	$(Q)rm -rf $(call project_dir,$(patsubst clean-%,%,$@))/$(patsubst clean-%,%,$@)

.PHONY: clean
clean:
	$(Q)$(MAKE) -C $(RRF_DIR) $(SUBMAKE_VARS) clean
	$(Q)$(MAKE) -C $(D3E_DIR) $(SUBMAKE_VARS) clean

.PHONY: clean-all
clean-all:
	$(Q)$(MAKE) -C $(RRF_DIR) $(SUBMAKE_VARS) clean-all
	$(Q)$(MAKE) -C $(D3E_DIR) $(SUBMAKE_VARS) clean-all
