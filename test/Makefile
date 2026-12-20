# Makefile
# See https://docs.cocotb.org/en/stable/quickstart.html for more info.
# `make` runs every module in COCOTB_TEST_MODULES in one simulation.
# For parallel runs, a single module, a test filter or Windows without make use `python run.py`.
#   make WAVES=1                  dump tb.fst
#   make GATES=yes                gate-level (needs gate_level_netlist.v and PDK_ROOT); runs the tests of gl_tests.txt

# defaults
SIM ?= icarus
FST ?= -fst # Use more efficient FST format
TOPLEVEL_LANG ?= verilog
SRC_DIR = $(PWD)/../src
# RTL list and order come from info.yaml (single source of truth).
PROJECT_SOURCES := $(shell python3 ../scripts/filelist.py --sep ' ')

# Behavioural model of the IHP SRAM macro (RTL and gate level simulation).
# SIM also skips the macro's blackbox declaration in src/sram_bb.v.
SRAM_MODEL = $(PWD)/sram_model/RM_IHPSG13_1P_256x16_c2_bm_bist.v $(PWD)/sram_model/RM_IHPSG13_1P_core_behavioral_bm_bist.v
VERILOG_SOURCES += $(SRAM_MODEL)
COMPILE_ARGS += -g2012 -DFUNCTIONAL -DSIM

ifdef WAVES
COMPILE_ARGS += -DDUMP
endif

ifneq ($(GATES),yes)

# RTL simulation:
SIM_BUILD				= sim_build/rtl
VERILOG_SOURCES += $(addprefix $(SRC_DIR)/,$(PROJECT_SOURCES))

else

# Gate level simulation: the modules and test cases of gl_tests.txt (the same list as `run.py --smoke`).
SIM_BUILD				= sim_build/gl
COMPILE_ARGS    += -DGL_TEST
# Fail before simulating if the list names a test that no longer exists (it would be dropped silently).
$(if $(filter 0,$(shell python3 gl_support.py check >&2; echo $$?)),,$(error gl_tests.txt is stale, see above))
COCOTB_TEST_MODULES := $(shell python3 gl_support.py modules)
# cocotb's Makefile pastes the filter into a shell command line unquoted, hence the quotes (a regex).
COCOTB_TEST_FILTER := '$(shell python3 gl_support.py filter)'
# Cell models for the PDK in $(PDK) (ihp-sg13cmos5l or ihp-sg13g2), e.g. sg13cmos5l_stdcell.v
PDK ?= ihp-sg13cmos5l
PDK_CELL_PREFIX = $(patsubst ihp-%,%,$(PDK))
PDK_LIBS_REF = $(PDK_ROOT)/$(PDK)/libs.ref
VERILOG_SOURCES += $(PDK_LIBS_REF)/$(PDK_CELL_PREFIX)_io/verilog/$(PDK_CELL_PREFIX)_io.v
# Newer PDK versions ship the UDP (user-defined primitive) models in a separate file
VERILOG_SOURCES += $(wildcard $(PDK_LIBS_REF)/$(PDK_CELL_PREFIX)_stdcell/verilog/$(PDK_CELL_PREFIX)_udp.v)
# Icarus before 13 leaves the `delayed_<pin>` nets of $setuphold undriven (every flip-flop reads X); the Tiny Tapeout
# gl_test job has Icarus 13, which drives them. For older versions use a copy of the model with the nets wired
# to the pins (same code as run.py: gl_support.py).
PDK_STDCELL = $(PDK_LIBS_REF)/$(PDK_CELL_PREFIX)_stdcell/verilog/$(PDK_CELL_PREFIX)_stdcell.v
ifeq ($(shell test `python3 gl_support.py iverilog-major` -ge 13 && echo yes),yes)
VERILOG_SOURCES += $(PDK_STDCELL)
else
VERILOG_SOURCES += $(shell python3 gl_support.py shim $(PDK_STDCELL) $(PWD)/sim_build/gl_stdcell_shim.v)
endif

# this gets copied in by the GDS action workflow
VERILOG_SOURCES += $(PWD)/gate_level_netlist.v

endif

# Allow sharing configuration between design and testbench via `include`:
COMPILE_ARGS 		+= -I$(SRC_DIR)

# Include the testbench sources:
VERILOG_SOURCES += $(PWD)/tb.v
TOPLEVEL = tb

# Python: the test directory (harness, models) and the assembler in ../sw.
export PYTHONPATH := $(PWD):$(PWD)/../sw:$(PYTHONPATH)

# List test modules to run, separated by commas and without the .py suffix (gate level: see above):
ifneq ($(GATES),yes)
COCOTB_TEST_MODULES = test_host
endif

# include cocotb's make rules to take care of the simulator setup
include $(shell cocotb-config --makefiles)/Makefile.sim
