"""仅原三份，每份单线程、30 秒共享预算，纯集合打包。"""
from unittest.mock import patch

from tools.benchmark_deep_relocation import ROOT
from tools.verify_deep_complete_hint import main


if __name__ == '__main__':
    with patch('solvers.warehouse_relocation_vns.solve', side_effect=AssertionError('禁止 VNS')), \
         patch('solvers.warehouse_deep_relocation_local.repair', side_effect=AssertionError('禁止局部搜索')):
        raise SystemExit(main(
            ROOT/'results/testing/deep-set-packing-20261225', backend='ortools_packing', mip_gap=0,
            extra_code=('modules/relocation/deep_packing_model.py', 'solvers/warehouse_deep_relocation_packing.py',
                        'tools/verify_deep_packing.py'),
            baseline='deep-cpsat-local-iterative-20261225 and deep-ortools-vns-warm-20261224 VNS, archived',
            hypotheses=['complete pattern generation, no initial solution for quantity',
                        'only fix objectives with exact bounds, no VNS or local repair']))
