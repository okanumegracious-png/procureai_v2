"""Tenant-scoped offline MLOps CLI."""
import argparse, json, sys
from mlops.baseline import evaluate_group_median_baseline
from mlops.data import DatasetNotReady,audit_all_workspaces,audit_price_dataset,extract_price_observations,resolve_tenant_database
from mlops.model import evaluate_price_candidate

def main(argv=None):
    parser=argparse.ArgumentParser(prog="procureai-mlops")
    parser.add_argument("command",choices=("audit","baseline","evaluate"))
    parser.add_argument("--master-db",help="Path to master SQLite database")
    parser.add_argument("--tenant-id",help="Explicit workspace ID for baseline/evaluation")
    parser.add_argument("--output",help="Optional path for a passing candidate artifact")
    args=parser.parse_args(argv)
    try:
        if args.command=="audit":
            result=audit_price_dataset(resolve_tenant_database(args.tenant_id,args.master_db)) if args.tenant_id else audit_all_workspaces(args.master_db)
        else:
            if not args.tenant_id: parser.error("--tenant-id is required for baseline and evaluate")
            path=resolve_tenant_database(args.tenant_id,args.master_db); audit=audit_price_dataset(path)
            ready=audit["ready_for_baseline"] if args.command=="baseline" else audit["ready_for_model"]
            if not ready:
                print(json.dumps(audit,indent=2,sort_keys=True)); return 2
            rows=extract_price_observations(path)
            if args.command=="baseline": result=evaluate_group_median_baseline(rows)
            else:
                import joblib
                model,result=evaluate_price_candidate(rows)
                if args.output and result["promotion"]["passed"]:
                    joblib.dump({"model":model,"metadata":result},args.output); result["candidate_artifact_saved"]=True
                elif args.output:
                    result["candidate_artifact_saved"]=False
                    result["candidate_artifact_reason"]="promotion_gate_not_passed"
        print(json.dumps(result,indent=2,sort_keys=True))
        if args.command=="evaluate" and not result["promotion"]["passed"]: return 3
        return 0
    except DatasetNotReady as exc:
        print(json.dumps({"ready_for_baseline":False,"error":str(exc)},indent=2)); return 2

if __name__=="__main__": sys.exit(main())
