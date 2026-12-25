"""离线核验持续局部修复和同轮前4邻域检查点；不增加客户求解。"""
from tools.benchmark_deep_relocation import ROOT
from tools.report_deep_local_repair import main


if __name__=='__main__':
    main(ROOT/'results/testing/deep-cpsat-local-iterative-20261225/runs_30s')
