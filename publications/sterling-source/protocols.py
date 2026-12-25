"""Scientific recipes for the separately distributed Sterling Lab data collection."""

from __future__ import annotations

import hashlib
import io
from pathlib import Path
from zipfile import ZipFile

from ase import Atoms
from ase.build import molecule
from build import ROOT, safe_xyz, step, xyz

AQUA = "%cpcm\n epsilon 4.0\nend"
SVP_FE = '%basis\n NewGTO Fe "def2-TZVP" end\nend'
TZ_FE_N = '%basis\n NewGTO Fe "def2-TZVPP" end\n NewGTO N "def2-TZVPP" end\nend'
HESS = "%geom\n Calc_Hess true\n Recalc_Hess 8\nend"
FREQ = "%freq\n Temp 298.15\n QuasiRRHO true\n QRRHORefFreq 100\nend"
STABILITY = "%scf\n STABPerform true\n STABRestartUHFifUnstable false\nend"
WB = "wB97X-D4 ma-def2-TZVPP RIJCOSX def2/J TightSCF"
UMA = {"task_name": "omol", "model_name": "uma-s-1", "device": "cuda"}
UMA_SP = (Path(__file__).parent / "templates/uma.py").read_text(encoding="utf-8")


def low(n):
    return {"method": "min", "count": n}


def opt(name, method, *blocks, **kwargs):
    return step(
        name, "\n".join(["! " + method, *blocks, "%pal nprocs 4 end", "%maxcore 2000"]), **kwargs
    )


def uma(name, q, m):
    return step(name, UMA_SP, engine="mlip", q=q, m=m, op="sp", opts=dict(UMA))


def relax():
    return opt("uma", "ExtOpt Opt", engine="mlip-extopt", opts=dict(UMA))


def cseed(key):
    return safe_xyz((ROOT / "examples" / "tutorials" / key / "step1.xyz").read_text(), key)[0]


def redox(lib):
    ladder = [
        uma("uma_anion", -1, 2),
        uma("uma_neutral", 0, 1),
        uma("uma_cation", 1, 2),
        opt("dft_anion", "SP " + WB, q=-1, m=2),
        opt("dft_neutral", "SP " + WB, q=0, m=1),
        opt("dft_cation", "SP " + WB, q=1, m=2),
    ]
    lib.job(
        "C1",
        "dma",
        "Dimethylaniline redox ladder",
        cseed("redox/dimethylaniline"),
        [
            opt(
                "conformers",
                "NATIVE-XTB GOAT",
                sample={"method": "boltzmann", "percent_cumulative": 95},
            ),
            opt("neutral", "Opt wB97X-D4 def2-SVP", sample={"method": "min", "window_kcalmol": 10}),
            *ladder,
        ],
        seed="N,N-dimethylaniline",
        notes=(
            "Six fixed-geometry energies per retained conformer. Compare oxidation "
            "E(+) minus E(0) and reduction E(0) minus E(\u2212) in eV."
        ),
    )
    panel_dft = [
        (settings, text.replace("def2/J TightSCF", "AutoAux")) for settings, text in ladder[3:]
    ]
    lib.job(
        "C1",
        "dft",
        "Dimethylaniline · DFT only",
        lib.frames("chemrefine", "Amine_redox/step8_structure_0-0.xyz"),
        panel_dft,
        seed="N,N-dimethylaniline, panel frame 0-0",
        level="fixed geometry",
        notes=(
            "CPU-only redox check. Score the anion, neutral and cation on the same input geometry."
        ),
    )
    # One independent record per substrate prevents cross-species global filtering.
    names = (
        "Dimethylaniline",
        "Piperidine",
        "Pyrrolidinylcyclohexene",
        "Indole",
        "Triethylamine",
        "DBU",
        "Pyrazole",
        "N-Benzylideneaniline",
    )
    smiles = (
        (ROOT / "examples/tutorials/redox/amines/oxidation_smiles.csv")
        .read_text(encoding="utf-8-sig")
        .splitlines()[1:]
    )
    for i, (title, smile) in enumerate(zip(names, smiles, strict=True)):
        seed = f"step8_structure_{i}-0.xyz"
        lib.job(
            "C1",
            f"panel-{i}",
            f"Redox panel {i + 1} · {title}",
            lib.frames("chemrefine", "Amine_redox/" + seed),
            [*ladder[:3], *panel_dft],
            seed=smile,
            level="fixed geometry",
            notes=(
                f"Rescore the deposited frame {i}-0 on both surfaces."
                " Use AutoAux as in the panel archive."
            ),
        )


def spin(lib):
    heme = cseed("spin/heme_catalyst")
    ladder = [
        opt("dft_quintet", "SP " + WB, m=5),
        opt("dft_triplet", "SP " + WB, m=3),
        opt("dft_singlet", "SP " + WB, m=1),
        uma("uma_quintet", 0, 5),
        uma("uma_triplet", 0, 3),
        uma("uma_singlet", 0, 1),
    ]
    lib.job(
        "C2",
        "heme",
        "Heme spin gaps after quintet optimization",
        heme,
        [opt("quintet", "Opt B3LYP D4 def2-SVP TightSCF", SVP_FE), *ladder],
        mult=5,
        seed="Fe(II) porphyrin, 49 atoms",
        notes="Compare each method to its quintet at one geometry. Keep all spin states.",
    )
    lib.job(
        "C2",
        "dft",
        "Heme DFT reference",
        lib.frames("chemrefine", "Heme_spin/step7_structure_0.xyz"),
        ladder[:3],
        mult=5,
        level="fixed geometry",
        seed="Heme_spin/step7_structure_0.xyz",
        notes="CPU-only ladder on the final deposited coordinates. Use E(state) minus E(quintet).",
    )
    lib.job(
        "C3",
        "benzophenone",
        "Benzophenone vertical gap and UV\u2013visible spectrum",
        cseed("spin/benzophenone"),
        [
            opt("goat", "GOAT NATIVE-XTB", sample={"method": "min", "window_kcalmol": 10}),
            opt(
                "uma",
                "ExtOpt Opt",
                engine="mlip-extopt",
                opts=dict(UMA),
                sample={"method": "boltzmann", "percent_cumulative": 95},
            ),
            opt("pbe", "Opt PBE def2-SVP LooseOpt LooseSCF", sample=low(3)),
            opt("refine", "Opt wB97X-D4 def2-TZVP", sample=low(1)),
            opt("singlet", "SP " + WB + " SMD(benzene)"),
            opt("triplet", "SP " + WB + " SMD(benzene)", m=3),
            opt(
                "spectrum",
                "B2PLYP D4 ma-def2-TZVPP SMD(benzene) AutoAux RIJCOSX TightSCF",
                "%tddft\n NRoots 20\nend",
            ),
        ],
        seed="Benzophenone",
        notes=(
            "Uses the ma-def2-TZVPP TDDFT basis stated on S18. Retain absorption "
            "energies and oscillator strengths."
        ),
    )
    lib.job(
        "C3",
        "td-diffuse",
        "Benzophenone TDDFT basis comparison",
        lib.frames("chemrefine", "Benzophenone_spin_TDDFT/step4_structure_0.xyz"),
        [
            opt(
                "spectrum",
                "B2PLYP D4 def2-TZVPPD SMD(benzene) AutoAux RIJCOSX TightSCF",
                "%tddft\n NRoots 20\nend",
            )
        ],
        seed="Benzophenone, deposited DFT minimum",
        level="fixed geometry",
        notes="Uses def2-TZVPPD from the deposited input template as a separate basis check.",
    )


def paths(lib):
    scan = (
        "%geom\n"
        " Simul_Scan true\n"
        " Scan B 19 5 = 1.46829, 2.80, 10 end\n"
        " Scan B 17 6 = 1.45385, 2.80, 10 end\n"
        "end"
    )
    c = cseed("transition_state")
    lib.job(
        "C4",
        "click",
        "Two-coordinate cycloaddition saddle search",
        c,
        [
            opt(
                "scan",
                "Opt B3LYP D3BJ def2-SVP",
                scan,
                op="pes",
                sample={"method": "max", "count": 5},
            ),
            opt("saddles", "OptTS B3LYP D3BJ def2-SVP", HESS, sample=low(3)),
            opt(
                "verify",
                "OptTS Freq B3LYP D3BJ def2-SVP",
                HESS,
                nms=True,
                opts={"target": "ts", "displacement_value": 1.0},
            ),
            opt("refine", "SP " + WB, sample=low(1)),
        ],
        seed="Phenyl azide + norbornene, deposited saddle",
        notes=(
            "Relax the five highest points. Reoptimize and check three candidates. "
            "Inspect both C\u2013N distances in the imaginary mode. Final energy follows "
            "the manuscript."
        ),
    )
    lib.job(
        "C4",
        "si-score",
        "Cycloaddition single point from the archive",
        lib.frames("chemrefine", "Huisgen_TS/step4_structure_0.xyz"),
        [opt("si_energy", "SP wB97X-D3BJ def2-TZVPPD RIJCOSX def2/J UKS GuessMix", AQUA)],
        seed="Huisgen_TS/step4_structure_0.xyz",
        level="fixed geometry",
        notes="Preserve the distinct supporting-file CPCM and functional choices for comparison.",
    )
    for alias, task, model in [
        ("uma", "omol", "uma-s-1"),
        ("esen", "omol", "esen-md-direct-all-omol"),
        ("mace-off", "mace_off", "medium"),
        ("mace-omol", "mace_omol", "extra_large"),
    ]:
        lib.job(
            "C4",
            alias,
            "Cycloaddition scan · " + model,
            c,
            [
                opt(
                    "scan",
                    "ExtOpt Opt",
                    scan,
                    op="pes",
                    engine="mlip-extopt",
                    opts={"task_name": task, "model_name": model, "device": "cuda"},
                )
            ],
            seed="Phenyl azide + norbornene",
            notes=(
                "Save all points of the simultaneous scan. Verify the selected checkpoint "
                "against the publication."
            ),
        )
    pdsteps = [
        relax(),
        opt("pbe", "Opt PBE def2-SVP LooseOpt LooseSCF"),
        opt("range", "Opt wB97X-D4 def2-TZVP"),
        opt("hybrid", "SP B2PLYP D4 def2-TZVP def2/J def2-TZVP/C RIJCOSX TightSCF"),
    ]
    lib.job(
        "C5",
        "pd",
        "Palladium conformer search and ranking",
        cseed("conformational_sampling"),
        [opt("goat", "NATIVE-XTB GOAT", sample=low(15)), *pdsteps],
        seed="Pd(PPh3)4",
        notes=(
            "Run a fresh GOAT search. The archive uses PBE without an explicit D4 "
            "keyword at step 3."
        ),
    )
    frames = lib.frames("chemrefine", "Pd_PPh3_4_conformers/step1.finalensemble.xyz")[:15]
    lib.job(
        "C5",
        "fixed",
        "Rerank 15 deposited palladium structures",
        frames,
        [relax(), opt("pbe_d4", "Opt PBE D4 def2-SVP LooseOpt LooseSCF"), *pdsteps[2:]],
        seed="GOAT frames 0 to 14",
        notes="Uses PBE-D4 from the manuscript. Match the rank of conformer 0 across methods.",
        level="fixed ensemble",
    )
    metal = [
        lib.frames("chemrefine", f"Pd_PPh3_4_conformers/Step4/step4_structure_{i}.xyz")[0]
        for i in range(15)
    ]
    lib.job(
        "C5",
        "double-hybrid",
        "Palladium double-hybrid energies",
        metal,
        pdsteps[-1:],
        seed="DFT structures 0 to 14",
        notes="CPU-only single points on the published optimized conformers. Match by ID.",
        level="fixed geometry",
    )


def binding(lib):
    cl = lib.frames("chemrefine", "Host-Guest/templates/cl.xyz")[0]
    water = molecule("H2O")
    hydrate = opt("hydrate", "XTB ALPB(water)", "%solvator\n nsolv 30\nend", q=-1, op="solvator")
    g = opt("cluster_g", "Opt Freq wB97X-D4 def2-SVP TightSCF", FREQ, q=-1)
    lib.job(
        "C6",
        "dock",
        "Chloride docking and stepwise hydration",
        cseed("host_guest"),
        [
            opt(
                "dock",
                "XTB",
                '%docker\n Guest "cl.xyz"\n GuestCharge -1\nend',
                op="docker",
                sample=low(5),
            ),
            opt(
                "uma",
                "ExtOpt Opt",
                q=-1,
                engine="mlip-extopt",
                opts=dict(UMA),
                sample={"method": "min", "window_kcalmol": 10},
            ),
            opt("complex", "Opt Freq wB97X-D4 def2-SVP TightSCF", FREQ, q=-1, sample=low(1)),
            hydrate,
            g,
        ],
        extra={
            "templates/cl.xyz": xyz(
                cl, "Cl- guest | Migliaro et al. | 10.1021/acs.jctc.5c01881.s002 | CC BY-NC 4.0"
            )
        },
        seed="Iodinated host and chloride",
        notes=(
            "Keep the host neutral during docking. All complexes are anionic. Keep "
            "every hydration size and analyze successive free energies."
        ),
    )
    bare = lib.frames("chemrefine", "XB_host-guest_microsolvation/step3_structure_0.xyz")
    shells = lib.frames(
        "chemrefine", "XB_host-guest_microsolvation/step4_structure_2_opt.solvator.solventbuild.xyz"
    )
    if [len(a) for a in shells] != [len(bare[0]) + 3 * k for k in range(1, 31)]:
        raise ValueError("Incomplete or misordered hydration series")
    lib.job(
        "C6",
        "shells",
        "Hydration series from zero to 30 waters",
        bare + shells,
        [g],
        seed="Published docked complex and SOLVATOR frames",
        charge=-1,
        level="fixed ensemble",
        notes=(
            "All sizes are distinct compositions. Retain every frame. Compare "
            "incremental G using c6-water."
        ),
    )
    lib.job(
        "C6",
        "water",
        "Water reference for cluster free energies",
        water,
        [opt("water", "Opt Freq wB97X-D4 def2-SVP TightSCF", FREQ)],
        seed="Isolated water from ASE",
        notes="Use the same thermochemistry convention as the cluster series.",
    )


def wang(lib):
    """Build each distinct spin solution, not a single multiplicity sweep for both singlets."""
    # The two pathways share the Me carbene and catalyst. Pin one record for each.
    specs = [
        ("carbene-me", "R1-Br_OSS", 1, "Me carbene, broken-symmetry singlet"),
        ("phsh", "PhSH", 1, "Thiophenol"),
        ("hat", "TS-R1-Br-H-SPh_OSS", 1, "Hydrogen transfer saddle"),
        ("pair", "R1-Br-H_SPh_complex_T", 3, "Triplet radical pair"),
        ("rebound", "TS-R1-Br-H-rebound", 3, "Radical rebound saddle"),
        ("br-h", "R1-Br-H_D", 2, "Doublet hydrogenated carbene fragment"),
        ("thiyl", "PhS_radical", 2, "Phenylthiyl radical"),
        ("pyridyl", "py_radical", 2, "Pyridylalkyl radical"),
        ("heme", "5P1", 5, "Quintet 5P1 porphyrin"),
        ("sulfide", "py-SPh", 1, "Insertion product"),
        ("polar", "TS-R1-Br-PhSH_CSS", 1, "Polar addition saddle A"),
        ("polar-b", "TSb-R1-Br-PhSH_CSS", 1, "Polar addition saddle B"),
        ("polar-c", "TSc-R1-Br-PhSH_CSS", 1, "Polar addition saddle C"),
        ("adduct", "R1-Br-PhSH_CSS", 1, "Polar adduct"),
        ("ylide-nh", "py-SPh_zwitterion-NH", 1, "N\u2013H zwitterion"),
        ("ylide-sh", "py-SPh_zwitterion-SH", 1, "S\u2013H zwitterion"),
        ("allyl", "PhS-allyl", 1, "Allyl phenyl sulfide"),
        ("carbene-h", "R1-H-Br_OSS", 1, "H carbene, broken-symmetry singlet"),
        ("attack-me", "TS-R1-Br-PhS-allyl_CSS", 1, "Me sulfide addition saddle"),
        ("attack-h", "TS-R1-H-Br-PhS-allyl_CSS", 1, "H sulfide addition saddle"),
        ("adduct-me", "R1-Br-PhS-allyl_CSS", 1, "Me sulfide adduct"),
        ("adduct-h", "R1-H-Br-PhS-allyl_CSS_opt", 1, "H sulfide adduct"),
        ("ylide-me", "py-SPh-allyl_zwitterion", 1, "Me sulfonium ylide"),
        ("ylide-h", "H-py-SPh-allyl_zwitterion", 1, "H sulfonium ylide"),
        ("shift-me", "TS-sigmatropic", 1, "Me rearrangement saddle"),
        ("shift-h", "TS_H-sigmatropic", 1, "H rearrangement saddle"),
        ("product-me", "py-allyl-SPh", 1, "Me rearrangement product"),
        ("product-h", "H-py-allyl-SPh", 1, "H rearrangement product"),
    ]
    hi = "wB97X-D3BJ def2-TZVPPD RIJCOSX def2/J TightSCF"
    for idx, (slug, stem, m, title) in enumerate(specs):
        frames = lib.frames("sulfur", stem + ".xyz")
        fe = "Fe" in frames[0].get_chemical_symbols()
        bs = stem.endswith("_OSS")
        ts = stem.startswith("TS")
        form = "UKS GuessMix" if bs else "UKS" if m > 1 else "RKS"
        station = "OptTS" if ts else "Opt"
        steps = [
            opt(
                "geometry",
                f"{station} Freq {form} B3LYP D3BJ def2-SVP TightSCF",
                AQUA,
                SVP_FE if fe else "",
                HESS if ts else "",
                FREQ.replace("298.15", "298.0"),
            ),
            opt("energy", f"SP {form} {hi}", AQUA),
        ]
        note = (
            "Check one imaginary mode against the reaction coordinate."
            if ts
            else "Verify zero imaginary modes."
        )
        if bs:
            steps.append(opt("triplet", "SP UKS " + hi, AQUA, m=3))
            note += " Use both spin expectations for Yamaguchi projection at the singlet geometry."
        k = lib.job(
            "J1" if idx < 16 else "J2",
            slug,
            title,
            frames,
            steps,
            mult=m,
            seed=stem + ".xyz",
            notes=note,
        )
        if slug in ("carbene-me", "heme"):
            lib.cases["J2"].append(k)
    crossing = "MECP-R1-Br-PhSH-dissoc.xyz"
    lib.job(
        "J1",
        "crossing",
        "Dissociation crossing check",
        lib.frames("sulfur", crossing),
        [opt("oss", "SP UKS GuessMix " + hi, AQUA), opt("quintet", "SP UKS " + hi, AQUA, m=5)],
        seed=crossing,
        level="crossing diagnostic",
        notes=(
            "Evaluate two energies at a deposited crossing. A new crossing "
            "optimization and a thermal barrier require separate treatment."
        ),
    )


def pal(lib):
    # Name fixes are explicit. The odd-electron species saved as Fe3Br-singlet
    # is the doublet in the table (S49). The code never infers a spin from parity.
    specs3 = [
        ("carbene", "Fe4_carbene--OSS", 1),
        ("carbene-css", "Fe4_carbene-singlet", 1),
        ("carbene-t", "Fe4_carbene-triplet", 3),
        ("carbene-q", "Fe4_carbene-quintet", 5),
        ("styrene", "sm-styrene", 1),
        ("concert", "TS-CyPConcert-singlet", 1),
        ("addition", "TS-CyPRadAdd-OSS", 1),
        ("addition-t", "TS-CyPRadAdd-triplet", 3),
        ("radical", "Int-Fe3_RadAdd-OSS", 1),
        ("radical-t", "INT-Fe3_alkyl_BnRad-triplet", 3),
        ("radical-t-b3", "INT-Fe3_alkyl_BnRad-triplet-B3LYP", 3),
        ("rebound", "TS-CyPRebound-OSS", 1),
        ("rebound-t", "TS-CyPRebound-triplet", 3),
        ("cis", "pdt-cis", 1),
        ("trans", "pdt-trans", 1),
    ]
    specs4 = [
        ("dibromide", "BnBr2", 1),
        ("radical", "BnBr_rad", 2),
        ("anion", "BnBr_anion-opt", 1),
        ("xat", "TS-Fe_BnBr2_OptTS_XAT_quintet", 5),
        ("xat-t", "Fe_BnBr2_OptTS_XAT_Triplet", 3),
        ("capture", "TS-Radical_Addition_ScanTS_hextet_opt", 6),
    ]
    for name, file in [("heme", "Fe2_heme"), ("bromide", "Fe2Br"), ("alkyl", "Fe2_alkylBr")]:
        for suffix, m in [("singlet", 1), ("triplet", 3), ("quintet", 5)]:
            specs4.append((name + "-" + str(m), file + "-" + suffix, m))
    for name, file in [
        ("heme-iii", "Fe3_heme"),
        ("bromide-iii", "Fe3Br"),
        ("alkyl-iii", "Fe3_alkylBr"),
    ]:
        for suffix, m in [("doublet", 2), ("quartet", 4), ("sextet", 6)]:
            if file == "Fe3_heme" and m == 6:
                suffix = "hextet"
            if file == "Fe3Br" and m == 2:
                suffix = "singlet"
            specs4.append((name + "-" + str(m), file + "-" + suffix, m))
    for case, specs in [("J3", specs3), ("J4", specs4)]:
        for slug, stem, m in specs:
            ts = stem.startswith("TS") or "OptTS" in stem
            bs = "OSS" in stem
            q = (
                -1
                if stem.startswith(("Fe2Br", "Fe2_alkyl", "BnBr_anion"))
                else 1
                if stem.startswith("Fe3_heme")
                else 0
            )
            form = "UKS GuessMix" if bs else "UKS" if m > 1 else "RKS"
            lo = "B3LYP D4 def2-TZVP" if slug == "radical-t-b3" else "r2SCAN-3c"
            basis = TZ_FE_N if slug == "radical-t-b3" else ""
            reaction = "OptTS" if ts else "Opt"
            seed = stem + ".xyz"
            a = lib.frames("cyclopropanation", seed)
            iron = "Fe" in a[0].get_chemical_symbols()
            steps = [
                opt(
                    "geometry",
                    f"{reaction} Freq {form} {lo} TightSCF",
                    AQUA,
                    HESS if ts else "",
                    basis,
                    FREQ,
                ),
                opt(
                    "table_sp",
                    f"SP {form} B3LYP D4 def2-TZVP TightSCF",
                    AQUA,
                    TZ_FE_N if iron else "",
                ),
            ]
            if iron:
                steps.append(opt("methods_sp", f"SP {form} B3LYP D4 def2-TZVPP TightSCF", AQUA))
            if iron and m == 1:
                steps.append(
                    opt(
                        "stability",
                        f"SP {form} NoPop B3LYP D4 def2-TZVP TightSCF",
                        AQUA,
                        TZ_FE_N,
                        STABILITY,
                    )
                )
            note = "Check saddle displacement and endpoints." if ts else "Check for a minimum."
            if iron:
                note += " Compare table and prose basis choices separately."
            if bs:
                note += " Confirm broken symmetry using spin and orbital overlap."
            if slug in ("concert", "carbene-css"):
                note += " Restricted solution reported unstable. Use as a control only."
            if stem == "Fe3Br-singlet":
                note += (
                    " The deposited filename says singlet. The table and odd electron count "
                    "require the doublet."
                )
            lib.job(
                case,
                slug,
                ("Transfer" if case == "J3" else "Activation") + " · " + slug.replace("-", " "),
                a,
                steps,
                charge=q,
                mult=m,
                seed=seed,
                notes=note,
            )
    lib.job(
        "J3",
        "radical-goat",
        "Search the styrene addition intermediate",
        lib.frames("cyclopropanation", "Int-Fe3_RadAdd-OSS.xyz"),
        [
            opt("goat", "NATIVE-XTB GOAT", sample=low(5)),
            opt("oss", "Opt Freq UKS GuessMix r2SCAN-3c TightSCF", AQUA, FREQ),
        ],
        seed="Int-Fe3_RadAdd-OSS.xyz",
        notes=(
            "The five-structure cap is a practical screening choice. Verify connectivity after xTB."
        ),
    )
    for label, m in [("Quartet", 4), ("Doublet", 2)]:
        stem = "MECP-Fe3_alkylBr_rad_add-" + ("opt-" if m == 4 else "") + "to" + label
        lib.job(
            "J4",
            "cross-" + str(m),
            "Capture crossing · sextet to " + label.lower(),
            lib.frames("cyclopropanation", stem + ".xyz"),
            [
                opt("sextet", "SP UKS B3LYP D4 def2-TZVP TightSCF", AQUA, TZ_FE_N),
                opt("lower", "SP UKS B3LYP D4 def2-TZVP TightSCF", AQUA, TZ_FE_N, m=m),
            ],
            mult=6,
            seed=stem + ".xyz",
            level="crossing diagnostic",
            notes="Check the two spin surfaces at the archived crossing geometry.",
        )
    for label, m, q in [("br", 2, 0), ("bromide", 1, -1)]:
        lib.job(
            "J4",
            label,
            "Bromine atom" if q == 0 else "Bromide ion",
            Atoms("Br", positions=[[0, 0, 0]]),
            [
                opt("low", "SP r2SCAN-3c TightSCF", AQUA),
                opt("high", "SP B3LYP D4 def2-TZVP TightSCF", AQUA),
            ],
            seed="Atomic bromine reference",
            charge=q,
            mult=m,
            notes=(
                "Atomic electronic reference. Use the atomic thermal correction for "
                "free-energy cycles."
            ),
        )
    a = lib.frames("cyclopropanation", "3r.xyz")[0]
    for slug, mirror in [("3r", False), ("mirror", True)]:
        mol = a.copy()
        if mirror:
            mol.positions[:, 0] *= -1
        lib.job(
            "J5",
            slug,
            "3r mirror control" if mirror else "Spirocycle 3r ECD",
            mol,
            [
                opt("goat", "NATIVE-XTB GOAT", sample=low(1)),
                opt("relax", "Opt r2SCAN-3c SMD(n-hexane) TightSCF"),
                opt("cd", "SP wB97X-D4 def2-TZVP TightSCF", "%tddft\n NRoots 10\n TDA false\nend"),
            ],
            seed="3r.xyz" + (" reflected through x=0" if mirror else ""),
            level="method adaptation",
            notes=(
                "S49 prints r2scan-2c. This runnable version assumes r2SCAN-3c. Apply a "
                "\u22120.40 eV shift and 0.20 eV Gaussian FWHM."
            ),
        )


def nickel(lib):
    for path in sorted(lib.sources["nickel"]):
        if "/._" in path:
            continue
        name = Path(path).stem
        alias = name.replace("*", "ts").replace("+", "-plus").lower()
        if alias == "tfe-":
            alias = "tfe-anion"
        q = {"TFE-": -1, "B-3+": 1}.get(name, 0)
        m = 1 if name in ("N2", "MDA", "TFE", "TFE-", "B-3+", "MeCN", "propene") else 2
        ts = "*" in name
        kind = "OptTS" if ts else "Opt"
        frames = lib.frames("nickel", path.split("/")[-1])
        provenance = name + ".xyz"
        if name == "B-1":
            # Retain the raw input for provenance. Ordinary optimization left
            # two methyl torsions imaginary on the validation host.
            resource(
                lib,
                "J6",
                "external/nickel/B-1-deposited.xyz",
                xyz(frames[0], "Kvasovs et al. | 10.1021/jacs.4c17586.s002 | CC BY-NC 4.0"),
            )
            frames = safe_xyz((lib.data / "hydride.xyz").read_text(), "Rotated hydride")
            kind = "TightOpt DefGrid3"
            provenance = "B-1, preoptimized with rotated methyl groups"
        lib.job(
            "J6",
            alias,
            "Nickel cycle · " + name,
            frames,
            [
                opt(
                    "geometry",
                    kind + " Freq wB97X-D4 def2-SVP CPCM(acetonitrile) TightSCF",
                    HESS if ts else "",
                    FREQ,
                ),
                opt("solution", "SP wB97X-D4 def2-TZVP SMD(acetonitrile) TightSCF"),
            ]
            + ([opt("gas", "SP wB97X-D4 def2-TZVP TightSCF")] if name == "N2" else []),
            seed=provenance,
            charge=q,
            mult=m,
            notes=(
                "Use tighter convergence to resolve both methyl rotors."
                if name == "B-1"
                else "Verify the saddle mode."
                if ts
                else "Reoptimize the deposited structure."
            )
            + (
                " Compare SMD and gas single points. Use the 1 atm gas reference in cycles."
                if name == "N2"
                else " Apply the 298.15 K, 1 M correction."
            ),
        )
    lib.job(
        "J6",
        "bts-5-tight",
        "Carbene-first saddle · tighter geometry",
        safe_xyz((lib.data / "rotated-ts.xyz").read_text(), "Reoriented MeCN"),
        [
            opt(
                "geometry",
                "OptTS TightOpt DefGrid3 Freq wB97X-D4 def2-SVP CPCM(acetonitrile) TightSCF",
                HESS.replace("Recalc_Hess 8", "Recalc_Hess 20"),
                FREQ,
            ),
            opt("solution", "SP wB97X-D4 def2-TZVP SMD(acetonitrile) TightSCF"),
        ],
        mult=2,
        seed="B*-5 with the acetonitrile methyl rotated 37 degrees",
        level="sensitivity check",
        notes=(
            "Test sensitivity to a low-frequency rotor with an alternate starting "
            "torsion, tighter optimization and a finer integration grid."
        ),
    )
    lib.job(
        "J6",
        "screen",
        "Nickel conformer search · B-4",
        lib.frames("nickel", "B-4.xyz"),
        [
            opt("goat", "NATIVE-XTB GOAT ALPB(acetonitrile)"),
            opt(
                "loose",
                "Opt PBE D4 def2-SVP CPCM(acetonitrile)",
                "%geom\n MaxIter 30\nend",
                sample=low(5),
            ),
            opt("refine", "Opt Freq wB97X-D4 def2-SVP CPCM(acetonitrile) TightSCF", FREQ),
            opt("solution", "SP wB97X-D4 def2-TZVP SMD(acetonitrile) TightSCF"),
        ],
        mult=2,
        seed="B-4.xyz",
        notes=(
            "Flexible-species template. Retain five after the PBE screen. Inspect "
            "convergence before reuse."
        ),
    )


# An independently executable check on the preprint's three-electron active space.
# The auxiliary JSON is saved alongside ChemRefine's standard electronic energy.
PINO = (Path(__file__).parent / "templates/pino.py").read_text(encoding="utf-8")


def rem(method, basis="aug-cc-pVTZ", job="sp", other="", solvent=""):
    return (
        f"$rem\n JOBTYPE {job}\n METHOD {method}\n BASIS {basis}\n MEM_TOTAL 6000\n"
        " SCF_CONVERGENCE 8\n MAX_SCF_CYCLES 500\n SYM_IGNORE TRUE\n"
        + (" SOLVENT_METHOD SMD\n" if solvent else "")
        + other
        + "\n$end\n"
        + (f"$smx\n solvent {solvent}\n$end\n" if solvent else "")
    )


def qstep(name, text):
    return step(name, text, engine="qchem", opts={"cores": 2, "save": True})


def hydrogen(lib):
    def triple(r, s):
        return Atoms("H3", positions=[[0, 0, -r], [0, 0, 0], [0, 0, s]])

    # Representative points only. Asymptotic r(H2) values below are
    # approximate starting distances and can be refined in separate H2 runs.
    cas = [
        triple(0.7552, 100.0),
        triple(0.75520872, 2.4959842),
        triple(0.956683, 0.956718),
        triple(2.4959842, 0.75520872),
        triple(100.0, 0.7552),
    ]
    base = (
        " UNRESTRICTED TRUE\n"
        " SCF_ALGORITHM DIIS_GDM\n"
        " INTERNAL_STABILITY TRUE\n"
        " INTERNAL_STABILITY_ITER 10\n"
        " POINT_GROUP_SYMMETRY FALSE\n"
        " INTEGRAL_SYMMETRY FALSE"
    )
    active = (
        base
        + "\n CAS_METHOD 2\n CAS_N_ELEC 3\n CAS_N_ORB 3\n CAS_M_S 1\n CAS_N_ROOTS 1\n CAS_SOLVER 0"
    )
    casjob = rem("HF", other=active)
    lib.job(
        "H3",
        "pyscf",
        "Doublet CASSCF and both fixed-orbital cations",
        cas,
        [
            step(
                "pino",
                PINO,
                engine="pyscf",
                op="sp",
                opts={"method": "hf", "basis": "aug-cc-pVTZ", "cores": 2, "device": "cpu"},
            )
        ],
        mult=2,
        seed="Five collinear H3 geometries",
        level="independent implementation",
        notes=(
            "PySCF ROHF reference and CASSCF(3,3). Singlet and triplet H3+ CASCI(2,3) "
            "share each neutral orbital set. Read pino.json."
        ),
    )
    for label, method, radius, eq in [
        ("cas", "HF", 0.95670, 0.7552),
        ("dft", "wB97M-V", 0.92643264, 0.74075),
        ("ccsdt", "CCSDT", 0.93, 0.745),
    ]:
        inp = casjob if label == "cas" else rem(method, other=base.replace("ITER 10", "ITER 25"))
        a = [
            triple(eq, 100.0),
            triple(eq, 2.495),
            triple(radius, radius),
            triple(2.495, eq),
            triple(100.0, eq),
        ]
        lib.job(
            "H3",
            label,
            "Doublet surface · " + ("CASSCF(3,3)" if label == "cas" else method),
            a,
            [qstep("surface", inp)],
            mult=2,
            seed="Five symmetric-path samples",
            level="surface samples",
            notes=(
                "Use the method-specific final energy in the raw output. The generic "
                "Q-Chem energy may be the SCF reference. Refine both the asymptote and "
                "saddle."
            ),
        )
    for name, m in [("singlet", 1), ("triplet", 3)]:
        frozen = f"@@@\n$molecule\n1 {m}\nread\n$end\n" + rem(
            "HF",
            other=(
                " UNRESTRICTED TRUE\n"
                " SCF_GUESS READ\n"
                " CAS_METHOD 1\n"
                " CAS_N_ELEC 2\n"
                " CAS_N_ORB 3\n"
                f" CAS_M_S {m - 1}\n"
                " CAS_N_ROOTS 1\n"
                " CAS_SOLVER 0\n"
                " GEN_SCFMAN TRUE\n"
                " POINT_GROUP_SYMMETRY FALSE\n"
                " INTEGRAL_SYMMETRY FALSE"
            ),
        ).replace("MAX_SCF_CYCLES 500", "MAX_SCF_CYCLES 0").replace(
            "SCF_CONVERGENCE 8", "SCF_CONVERGENCE 1"
        )
        lib.job(
            "H3",
            "pino-" + name,
            "PINO ionization · " + name,
            cas,
            [qstep("ionize", casjob + "\n" + frozen)],
            mult=2,
            seed="Neutral-path H3 geometries",
            level="fixed-orbital protocol",
            notes=(
                "Keep both linked jobs together. Audit the read orbitals and extract "
                "neutral and ionic energies separately from Q-Chem."
            ),
        )
    # Preserve H2 and H as actual Q-Chem fragments, outside job-one rewriting.
    for i, a in enumerate(cas[:3]):
        z = a.get_positions()[:, 2]
        text = (
            f"$molecule\n0 2\n--\n0 1\nH 0 0 {z[0]}\nH 0 0 0\n--\n0 2\nH 0 0 {z[2]}\n$end\n"
            + rem(
                "wB97M-V", other=base + "\n EDA2 1\n GEN_SCFMAN_EDA2 1\n EDA_VCT_A 1\n EDA_POL_A 1"
            )
        )
        resource(lib, "H3", f"external/H3/almo-{i}.in", text)


def resource(lib, case, path, txt):
    p = lib.dest / path
    p.parent.mkdir(exist_ok=True, parents=True)
    p.write_text(txt, encoding="utf-8", newline="\n")
    lib.extra.setdefault(case, []).append(path)


def lewis(lib):
    # Pin the upstream teaching inputs and their license. Do not ship or execute
    # any third-party Python or compiled files from the download.
    raw = (lib.data / "pya_source").read_bytes()
    if (
        hashlib.sha256(raw).hexdigest()
        != "7bc3579b4bfe7e19a43609278a4c1b36db1a2231be6b78ccd9e3a167f55d7f87"
    ):
        raise ValueError("PyA3EDA example revision changed")
    with ZipFile(io.BytesIO(raw)) as arch:
        optimizer = next(
            n
            for n in arch.namelist()
            if n.endswith("/examples/diels-alder/templates/rem/geom_opt.rem")
        )
        settings = arch.read(optimizer).decode("utf-8").strip()
        for name in arch.namelist():
            s = name.split("/", 1)[1]
            if s.startswith("examples/diels-alder/"):
                s = s.removeprefix("examples/diels-alder/")
                if not s.endswith((".xyz", ".in", ".rem", ".yaml")):
                    continue
            elif s != "LICENSE":
                continue
            if ".." in s or s.startswith("/"):
                raise ValueError(s)
            text = arch.read(name).decode("utf-8")
            if s.endswith(".xyz"):
                # The upstream teaching geometries are placeholders. Preserve
                # fragment order and the charge/multiplicity line PyA3EDA reads.
                text = (lib.data / "eda-inputs" / Path(s).name).read_text(encoding="utf-8")
                if text.splitlines()[1].strip() != "0 1":
                    raise ValueError("Missing state for " + s)
            if s.endswith("/opt_base.rem"):
                text = text.rstrip() + "\n" + settings + "\n"
            if s.endswith("/geom_opt.rem"):
                text = "$comment\nGeometry thresholds are in opt_base.rem.\n$end\n"
            if s.endswith("_cat.rem"):
                text = "".join(
                    line
                    for line in text.splitlines(keepends=True)
                    if not line.lstrip().startswith("SCF_CONVERGENCE")
                )
            resource(lib, "EDA", "external/PyA3EDA/" + s, text)
            if s.endswith(".xyz"):
                stem = Path(s).stem
                ts = stem.startswith(("ts_", "tscomplex"))
                a = safe_xyz(text, stem)
                sc = rem("wB97X-V", "def2-SVP", job="ts" if ts else "opt", solvent="water")
                fq = rem("wB97X-V", "def2-SVP", job="freq", solvent="water")
                energy = rem("wB97M-V", "def2-TZVPPD", solvent="water")
                lib.job(
                    "EDA",
                    stem.lower().replace("_", "-"),
                    "BF3 example · " + stem,
                    a,
                    [qstep("relax", sc), qstep("hessian", fq), qstep("energy", energy)],
                    seed=stem + ".xyz",
                    level="reconstructed example",
                    notes=(
                        "New Diels\u2013Alder seed. Verify the Q-Chem stationary point "
                        "and use PyA3EDA for the fragment decomposition."
                    ),
                )


def make_workflows(lib):
    redox(lib)
    spin(lib)
    paths(lib)
    binding(lib)
    train(lib)
    wang(lib)
    pal(lib)
    nickel(lib)
    hydrogen(lib)
    lewis(lib)


def train(lib):
    # The paper does not deposit full split memberships or the perturbed frames.
    # Keep the small, rerunnable teaching set separate from the expensive rebuild.
    from analysis_tools import sampling_sets

    ensemble = lib.frames("chemrefine", "Decane_MLIPs_NMS/step1.finalensemble.xyz")
    lo = "Opt Freq wB97X-D4 def2-SVP SMD(o-dichlorobenzene) TightSCF"
    lib.job(
        "C7",
        "prepare",
        "Decane equilibrium geometries and normal modes",
        ensemble,
        [opt("minima", lo, FREQ, nms=True, opts={"target": "minimum"})],
        seed="470 deposited decane conformers",
        level="full input",
        notes=(
            "Retain all optimized modes. Use the preparation command to form the three"
            " datasets from these DFT results."
        ),
    )
    lib.job(
        "C7",
        "goat",
        "Regenerate the decane ensemble",
        cseed("mlip_training"),
        [opt("goat", "NATIVE-XTB GOAT")],
        seed="Decane",
        level="alternative",
        notes=(
            "Optional fresh stochastic search. Use the deposited ensemble for the "
            "shared preparation."
        ),
    )
    source = lib.data / "decane-smoke/outputs/step1_decane"
    if source.exists():
        pilot = sampling_sets(source, 16)
    else:
        pilot = {
            k: safe_xyz((lib.data / ("pilot-" + k + ".xyz")).read_text(), k)
            for k in ("equilibrium", "nms", "mixed")
        }
    for geoms in pilot.values():
        if len(geoms) != 16:
            raise ValueError("Expected the 16-frame pilot")
    for dataset, frames in pilot.items():
        for kind in ["scratch", "tune"]:
            tune = kind == "tune"
            args = {
                "task_name": "mace_off",
                "device": "cuda",
                "valid_fraction": 0.1,
                "test_fraction": 0.1,
                "seed": 42,
            }
            if tune:
                args["model_name"] = "medium"
            cfg = """name: $RUN_NAME
work_dir: $RUN_DIR
train_file: $TRAIN_SET
valid_file: $VALID_SET
test_file: $TEST_SET
device: $DEVICE
seed: $SEED
batch_size: 10
valid_batch_size: 1
optimizer: adam
max_num_epochs: 20
lr: 0.01
weight_decay: 5.0e-7
energy_weight: 1.0
forces_weight: 100.0
"""
            if tune:
                cfg += "foundation_model: $FOUNDATION_MODEL\nE0s: foundation\n"
            else:
                cfg += """model: MACE
E0s: average
hidden_irreps: "128x0e + 128x1o"
num_interactions: 2
correlation: 3
max_ell: 3
num_radial_basis: 8
r_max: 5.0
"""
            if dataset == "mixed" and not tune:
                lib.job(
                    "C7",
                    "quick",
                    "CPU check · decane to MACE",
                    frames,
                    [
                        step("labels", "! NATIVE-XTB EnGrad"),
                        step(
                            "fit",
                            cfg.replace("max_num_epochs: 20", "max_num_epochs: 1"),
                            engine="mlip-train",
                            opts={**args, "device": "cpu", "cores": 2},
                        ),
                    ],
                    seed="Mixed decane pilot",
                    level="software check",
                    notes="CPU check with xTB labels and one epoch. Verify the model handoff only.",
                )
            lib.job(
                "C7",
                dataset + "-" + kind,
                ("Fine-tune MACE-OFF" if tune else "Train MACE from scratch") + " · " + dataset,
                frames,
                [
                    opt("labels", "wB97X-D4 def2-SVP SMD(o-dichlorobenzene) EnGrad TightSCF"),
                    step("fit", cfg, engine="mlip-train", opts=args),
                ],
                seed="Decane " + dataset + " pilot",
                level="training pilot",
                notes=(
                    "16-frame native-xTB pilot. Relabel with DFT before fitting. For "
                    "production replace with the DFT-derived set and review the update budget."
                ),
            )
    resource(
        lib,
        "C7",
        "external/decane/dynamics.py",
        (Path(__file__).parent / "dynamics.py").read_text(),
    )
    resource(
        lib,
        "C7",
        "external/decane/seed.xyz",
        xyz(
            pilot["equilibrium"][0],
            "Migliaro et al. | 10.1021/acs.jctc.5c01881.s002 | CC BY-NC 4.0",
        ),
    )
    for label, method in (("dft", "wB97X-D4 def2-SVP"), ("xtb", "NATIVE-XTB")):
        resource(
            lib,
            "C7",
            f"external/decane/{label}.inp",
            "! MD "
            + method
            + " SMD(o-dichlorobenzene)\n"
            + """%md
 Timestep 0.5_fs
 Initvel 298.15_K
 Thermostat NHC 298.15_K Timecon 10.0_fs
 Dump Position Stride 1 Filename "trajectory.xyz"
 Run 10
end
* xyzfile 0 1 seed.xyz
""",
        )
