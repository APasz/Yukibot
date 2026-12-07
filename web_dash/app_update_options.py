"""Branch labels shared by app properties and update controls."""

from apps._updater import AppUpdateInfo


def update_branch_option_label(*, branch_id: str, label: str) -> str:
    return label if label.casefold() == branch_id.casefold() else f"{label} ({branch_id})"


def update_branch_options(update_info: AppUpdateInfo) -> dict[str, str]:
    return {
        branch.branch_id: update_branch_option_label(branch_id=branch.branch_id, label=branch.label)
        for branch in update_info.branches
    }
