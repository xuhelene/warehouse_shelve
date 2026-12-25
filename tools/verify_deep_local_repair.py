"""固定原三份，单轮30秒共享预算、单线程验证局部CP相对当轮VNS初解的改善。"""
from tools.benchmark_deep_relocation import ROOT
from tools.verify_deep_complete_hint import main


if __name__=='__main__':
    raise SystemExit(main(ROOT/'results/testing/deep-cpsat-local-repair-20261224',
                         extra_code=('tools/verify_deep_local_repair.py',),
                         baseline='deep-cpsat-complete-hint-20261224; archived, not rerun',
                         hypotheses=['release 2-4 related groups with same-floor predecessor/successor closure',
                                     'freeze all other groups; at most 4 serial neighborhoods in remaining shared budget',
                                     'complete feasible hints; basic presolve on and probing off',
                                     'paired improvement vs same-run VNS initializer; local proof never global proof']))
