from maximo_service import get_object


def get_pending_po_approvals():

    return get_object(
        object_name="MXAPIPO",
        where='status="WAPPR"',
        page_size=100
    )


def get_pending_pr_approvals():

    return get_object(
        object_name="MXAPIPR",
        where='status="WAPPR"',
        page_size=100
    )


def get_pending_contract_approvals():

    return get_object(
        object_name="MXAPICONTRACT",
        where='status="WAPPR"',
        page_size=100
    )