"""原三份单轮30秒共享预算、单线程；比较初解、前4邻域及持续修复。"""
from tools.benchmark_deep_relocation import ROOT
from tools.verify_deep_complete_hint import main


if __name__=='__main__':
    raise SystemExit(main(ROOT/'results/testing/deep-cpsat-local-iterative-20261225',
                         extra_code=('tools/verify_deep_local_iterative.py',),
                         baseline='deep-cpsat-local-repair-20261224; archived, not rerun',
                         hypotheses=['first four neighborhoods retain previous ranking; save same-run checkpoint',
                                     'continue to shared deadline; interleave 2/3/4 groups and preserve predecessor closure',
                                     'include shared-floor release candidates across owners; original owner constraints retained',
                                     'after quantity upper bound continue local fee improvement; single worker',
                                     'only original three dates, one run each; no additional standalone VNS runs']))
