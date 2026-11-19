from .approval_service import (
    get_pending_po_approvals,
    get_pending_pr_approvals,
    get_pending_contract_approvals
)


def build_approval_summary():

    po = get_pending_po_approvals()
    pr = get_pending_pr_approvals()

    po_records = po.get("member", [])
    pr_records = pr.get("member", [])

    lines = []

    lines.append("APPROVAL DASHBOARD")
    lines.append("")

    # --------------------------------------------------
    # POs
    # --------------------------------------------------

    lines.append(
        f"Purchase Orders Awaiting Approval: "
        f"{len(po_records)}"
    )

    lines.append("")

    for record in po_records[:10]:

        lines.append(
            f"PO {record.get('ponum')} | "
            f"{record.get('vendor')} | "
            f"{record.get('description')}"
        )

    lines.append("")

    # --------------------------------------------------
    # PRs
    # --------------------------------------------------

    lines.append(
        f"Purchase Requisitions Awaiting Approval: "
        f"{len(pr_records)}"
    )

    lines.append("")

    for record in pr_records[:10]:

        lines.append(
            f"PR {record.get('prnum')} | "
            f"{record.get('requestedby')} | "
            f"{record.get('description')}"
        )

    lines.append("")

    lines.append(
        f"Total Pending Approvals: "
        f"{len(po_records) + len(pr_records)}"
    )

    return "\n".join(lines)