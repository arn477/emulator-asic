"""
LibreLane plugin: extend the tile's Metal4 power stripes over the IHP SRAM
macro (see odb_stripes.py for what the step does and why).

Based on Ken Pettit's librelane_plugin_prism_pdn.py from
https://github.com/kdp1965/ihp-um-janestreet-prism.

LibreLane loads this file automatically, as it imports any librelane_plugin_*
module from the directory it runs in (the repository root). The "meta" block
in src/config.json runs the step right after OpenROAD.GeneratePDN.
"""
import os
from decimal import Decimal

from librelane.config import Variable
from librelane.steps import Step
from librelane.steps.odb import OdbpyStep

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
