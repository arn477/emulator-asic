"""
LibreLane plugin: extend the tile's Metal4 power stripes over the IHP SRAM
macro (see odb_stripes.py for what the step does and why).

Based on Ken Pettit's librelane_plugin_prism_pdn.py from
https://github.com/kdp1965/ihp-um-janestreet-prism.

LibreLane loads this file automatically, as it imports any librelane_plugin_*
module from the directory it runs in (the repository root). The "meta" block
in src/config.json runs the step right after OpenROAD.GeneratePDN.
"""
import importlib.util
import os
from decimal import Decimal

from librelane.config import Variable
from librelane.common import Path
from librelane.steps import Step
from librelane.steps.odb import OdbpyStep
from librelane.steps.openroad import IRDropReport, OpenROADStep, RepairDesignPostGRT
from librelane.steps.step import StepException
import re
from librelane.common import aggregate_metrics

HERE = os.path.dirname(os.path.abspath(__file__))


@Step.factory.register()
class ExtendPowerStripes(OdbpyStep):
    id = "Project.ExtendPowerStripes"
    name = "Extend Power Stripes Over the IHP SRAM"

    config_vars = [
        Variable("EXTEND_STRIPES_LAYER", str, "The tile's vertical single-layer PDN layer, which is also the layer of the IHP SRAM's power columns.", default="Metal4"),
        Variable("EXTEND_STRIPES_CLEARANCE", Decimal, "Spacing kept between a drawn stripe and the tile's signal pins on the stripe layer.", units="µm", default=Decimal("0.24")),
        Variable("EXTEND_STRIPES_PIN_FACE_MARGIN", Decimal, "No rail via stack within this distance of a macro edge that carries pins (the stack would block the pins' escape); 0 leaves pdngen's stacks alone.", units="µm", default=Decimal("3")),
        Variable("EXTEND_STRIPES_SRAM_ARRAY_EVERY_OTHER", bool, "In each bit-cell array of an IHP SRAM, add a VPWR/VGND stripe pair on every other available pair position (the grid's pairs stay; the macro's standard-cell band is left as the grid gives it).", default=False),
    ]

    def get_script_path(self):
        return os.path.join(HERE, "odb_stripes.py")

    def get_command(self):
        cmd = super().get_command() + [
            "--layer", self.config["EXTEND_STRIPES_LAYER"],
            "--clearance", str(self.config["EXTEND_STRIPES_CLEARANCE"]),
            "--pin-face-margin", str(self.config["EXTEND_STRIPES_PIN_FACE_MARGIN"]),
        ]
        if self.config["EXTEND_STRIPES_SRAM_ARRAY_EVERY_OTHER"]:
            cmd += ["--sram-array-every-other"]
        return cmd


@Step.factory.register()
class CheckExtendedPowerGrid(OpenROADStep):
    """PSM connectivity check of the power grid as it is after ExtendPowerStripes.

    OpenROAD.GeneratePDN checks the grid right after pdngen, before ExtendPowerStripes has
    connected the SRAM macros, so the design__power_grid_violation__count it records (12430
    on this design) describes a grid that is not the final one.  This step repeats the check on the
    final grid and replaces the metric, so that Checker.PowerGridViolations (ERROR_ON_PDN_VIOLATIONS)
    gates on the real connectivity.  A net whose report is missing counts as one violation."""

    id = "Project.CheckExtendedPowerGrid"
    name = "Check Power Grid After ExtendPowerStripes"

    config_vars = OpenROADStep.config_vars

    def get_script_path(self):
        return os.path.join(HERE, "scripts", "pdn_final_check.tcl")

    def run(self, state_in, **kwargs):
        views_updates, metrics_updates = super().run(state_in, **kwargs)
        nets = list(self.config["VDD_NETS"] or [self.config["VDD_PIN"]]) + list(
            self.config["GND_NETS"] or [self.config["GND_PIN"]]
        )
        for net in nets:
            report = os.path.join(self.step_dir, f"{net}-grid-errors.rpt")
            # A missing report or a missing PSM-0040 "all shapes connected" statement counts as a violation
            # (scripts/pdn_grid_status.py, self-tested in CI).
            log = os.path.join(self.step_dir, "project-checkextendedpowergrid.log")
            log_text = open(log, encoding="utf8").read() if os.path.exists(log) else ""
            count = pdn_grid_status.net_violations(report, log_text, net)
            metrics_updates[f"design__power_grid_violation__count__net:{net}"] = count
        return views_updates, aggregate_metrics(
            metrics_updates, {"design__power_grid_violation__count": (0, sum)}
        )


_spec0 = importlib.util.spec_from_file_location("pdn_grid_status", os.path.join(HERE, "scripts", "pdn_grid_status.py"))
pdn_grid_status = importlib.util.module_from_spec(_spec0)
_spec0.loader.exec_module(pdn_grid_status)

@Step.factory.register()
class RepairDesignPostAntenna(RepairDesignPostGRT):
    """OpenROAD.RepairDesignPostGRT that repairs to a max fanout one lower than the SDC's, leaving room for the
    antenna diode that RepairAntennas puts on a net: STA counts the diode as a load, the resizer does not
    (scripts/repair_design_post_antenna.tcl)."""

    id = "Project.RepairDesignPostAntenna"
    name = "Repair Design (Post-Global Routing, After Antenna Repair)"

    config_vars = RepairDesignPostGRT.config_vars + [
        Variable("ANTENNA_DIODE_FANOUT_RESERVE", int, "Loads below MAX_FANOUT_CONSTRAINT that this step repairs to, so that an antenna diode on a net does not push it over the limit in STA.", default=1),
    ]

    def get_script_path(self):
        return os.path.join(HERE, "scripts", "repair_design_post_antenna.tcl")


_IR_NET_RX = re.compile(r"Net\s*:\s*(\S+)")
_IR_FIELDS = {
    "supply": re.compile(r"Supply voltage\s*:\s*([\d.+\-eE]+)\s*V"),
    "worst": re.compile(r"Worstcase IR drop\s*:\s*([\d.+\-eE]+)\s*V"),
    "avg": re.compile(r"Average IR drop\s*:\s*([\d.+\-eE]+)\s*V"),
}


def _ir_metrics_per_net(report: str, suffix: str = ""):
    """OpenROAD.IRDropReport records only the first net of irdrop.rpt (VPWR) as ir__drop__*.  Read every net's block
    and return ir__{supply,drop__worst,drop__avg}{suffix}__net:<net> for all of them (VPWR and VGND)."""
    out = {}
    for block in report.split("########## IR report")[1:]:
        m = _IR_NET_RX.search(block)
        if not m:
            raise StepException("IR drop report: a block without a 'Net :' line.")
        net = m[1]
        for key, rx, name in (("supply", _IR_FIELDS["supply"], "ir__supply"), ("worst", _IR_FIELDS["worst"], "ir__drop__worst"),
                              ("avg", _IR_FIELDS["avg"], "ir__drop__avg")):
            v = rx.search(block)
            if not v:
                raise StepException(f"IR drop report: no '{key}' value for net {net}.")
            out[f"{name}{suffix}__net:{net}"] = Decimal(float(v[1]))
    return out


@Step.factory.register()
class IRDropReportAllNets(IRDropReport):
    """OpenROAD.IRDropReport with VPWR and VGND both recorded (the stock step keeps only the first net).  Runs on
    VSRC_LOC_FILES: the pessimistic source set (one end of each stripe), which is what check_pd_metrics.py gates on."""

    id = "Project.IRDropReport"
    name = "IR Drop Report (all nets, pessimistic sources)"

    def run(self, state_in, **kwargs):
        views_updates, metrics_updates = super().run(state_in, **kwargs)
        with open(os.path.join(self.step_dir, "irdrop.rpt")) as f:
            metrics_updates.update(_ir_metrics_per_net(f.read()))
        return views_updates, metrics_updates


@Step.factory.register()
class IRDropReportBestCase(IRDropReport):
    """The same analysis with IRDROP_BESTCASE_VSRC_LOC_FILES: ideal sources at both ends of every stripe, the
    best case that the geometry allows.  Recorded under ir__*__bestcase__net:<net>; the stock ir__drop__* keys
    stay those of the pessimistic run."""

    id = "Project.IRDropReportBestCase"
    name = "IR Drop Report (best-case sources)"

    config_vars = IRDropReport.config_vars + [
        Variable("IRDROP_BESTCASE_VSRC_LOC_FILES", dict[str, Path], "PSM location files of the best-case (both stripe ends) source set.")
    ]

    def run(self, state_in, **kwargs):
        self.config = self.config.copy(VSRC_LOC_FILES=self.config["IRDROP_BESTCASE_VSRC_LOC_FILES"])
        views_updates, metrics_updates = super().run(state_in, **kwargs)
        for k in ("ir__voltage__worst", "ir__drop__avg", "ir__drop__worst"):
            metrics_updates.pop(k, None)
        with open(os.path.join(self.step_dir, "irdrop.rpt")) as f:
            metrics_updates.update(_ir_metrics_per_net(f.read(), "__bestcase"))
        return views_updates, metrics_updates


# ---- The IHP SRAM LEF carries a Metal4 OBS band (y 39.085-45.205 on the 256x16
# macro) between the VDD! and VDDARRAY! segments of every power column.  The GDS
# has no metal there; the band only stands in for the gap.  The tile stripes that
# feed both segments cross it, and OpenROAD's IR-drop analysis (LibreLane >=
# 3.1.0.dev6) reports each crossing as PSM-0043 "Shorted shape on net VPWR to
# instance ..." followed by a failing PSM-0069.  trim_sram_lef.py cuts the power
# columns out of the band; the flow below hands every step a trimmed LEF copy
# (written to <run dir>/trimmed_lef/).  Pins are byte-identical.  Source:
# kdp1965/ihp-um-janestreet-prism, SramClassic.
import dataclasses  # noqa: E402
import importlib.util  # noqa: E402

from librelane.flows import Flow  # noqa: E402
from librelane.flows.classic import Classic  # noqa: E402
from librelane.logging import info  # noqa: E402

_spec = importlib.util.spec_from_file_location("trim_sram_lef", os.path.join(HERE, "trim_sram_lef.py"))
trim_sram_lef = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(trim_sram_lef)


@Flow.factory.register()
class SramClassic(Classic):
    """Classic flow with the SRAM LEF's Metal4 OBS band trimmed around the power columns.
    Select with "flow": "SramClassic" in the config's meta block."""

    def run(self, initial_state, **kwargs):
        from librelane.common import Path

        layer = self.config.get("EXTEND_STRIPES_LAYER") or "Metal4"
        out_dir = os.path.join(self.run_dir, "trimmed_lef")
        macros = dict(self.config.get("MACROS") or {})
        changed = False
        for name, macro in list(macros.items()):
            lefs = []
            for lef in macro.lef:
                with open(lef) as f:
                    text = f.read()
                trimmed, report = trim_sram_lef.trim(text, layer)
                if trimmed == text:
                    lefs.append(lef)
                    continue
                os.makedirs(out_dir, exist_ok=True)
                out = os.path.join(out_dir, os.path.basename(str(lef)))
                with open(out, "w") as f:
                    f.write(trimmed)
                info(f"[SramClassic] {name}: {report[0].split(': ', 1)[1]}; using {out}")
                for line in report[1:]:
                    info(f"[SramClassic]     {line}")
                lefs.append(Path(out))
                changed = True
            if changed:
                macros[name] = dataclasses.replace(macro, lef=lefs)
        if changed:
            self.config = self.config.copy(MACROS=macros)
            if getattr(self, "config_resolved_path", None):
                with open(self.config_resolved_path, "w") as f:
                    f.write(self.config.dumps())
        return super().run(initial_state, **kwargs)
