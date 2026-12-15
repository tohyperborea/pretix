$(function () {
    var storageKey = "pretix.sideburn.dgm.collapse:" + window.location.pathname;

    function collapsePanel(el) {
        return $(el).closest(".dgm-collapse-panel, .dgm-category-panel");
    }

    function collapseBodies() {
        return $(".dgm-collapse-panel > .collapse, .dgm-category-panel > .collapse");
    }

    function loadState() {
        try {
            return JSON.parse(localStorage.getItem(storageKey) || "{}") || {};
        } catch (e) {
            return {};
        }
    }

    function saveState(state) {
        try {
            localStorage.setItem(storageKey, JSON.stringify(state));
        } catch (e) {
            // Ignore quota / private-mode failures
        }
    }

    function remember($collapse, expanded) {
        var id = $collapse.attr("id");
        if (!id) {
            return;
        }
        var state = loadState();
        state[id] = !!expanded;
        saveState(state);
    }

    function setCaret($collapse, expanded) {
        var $toggle = collapsePanel($collapse).find(
            "> .panel-heading .dgm-collapse-toggle, > .panel-heading .dgm-category-toggle"
        );
        $toggle.attr("aria-expanded", expanded ? "true" : "false");
        $toggle.find("i.fa")
            .toggleClass("fa-caret-right", !expanded)
            .toggleClass("fa-caret-down", expanded);
    }

    collapseBodies().on("show.bs.collapse", function () {
        setCaret(this, true);
        remember($(this), true);
    }).on("hide.bs.collapse", function () {
        setCaret(this, false);
        remember($(this), false);
    });

    // Restore previously open sections for this page
    var state = loadState();
    collapseBodies().each(function () {
        var id = this.id;
        if (id && state[id]) {
            $(this).collapse("show");
        }
    });

    $(document).on("click", "[data-dgm-expand-all]", function () {
        collapseBodies().collapse("show");
    });
    $(document).on("click", "[data-dgm-collapse-all]", function () {
        collapseBodies().collapse("hide");
    });

    $(document).on("click", "[data-dgm-rename-toggle]", function (e) {
        e.preventDefault();
        var $panel = collapsePanel(this);
        $panel.find(".dgm-category-display").addClass("hidden");
        $panel.find(".dgm-category-rename").removeClass("hidden")
            .find('input[name="name"]').trigger("focus");
    });

    $(document).on("click", "[data-dgm-rename-cancel]", function (e) {
        e.preventDefault();
        var $panel = collapsePanel(this);
        var $form = $panel.find(".dgm-category-rename");
        $form.addClass("hidden")
            .find('input[name="name"]').val(
                $panel.find(".dgm-collapse-title").first().text().trim()
            );
        $panel.find(".dgm-category-display").removeClass("hidden");
    });

    $(document).on("click", "button[data-dgm-confirm]", function (e) {
        e.preventDefault();
        if (!window.confirm($(this).attr("data-dgm-confirm"))) {
            return;
        }
        var formId = $(this).attr("form");
        if (formId) {
            document.getElementById(formId).submit();
        }
    });

    $(document).on("submit", "form[data-dgm-confirm-form]", function (e) {
        if (!window.confirm($(this).attr("data-dgm-confirm-form"))) {
            e.preventDefault();
        }
    });

    var $decisionModal = $("#dgm-decision-modal");
    var decisionFormId = null;
    var decisionPrepare = null;

    function decisionCopy(decision, opts) {
        opts = opts || {};
        var isApprove = decision === "approve";
        var account = opts.account || "";
        var group = opts.group || "";
        var count = opts.count || 0;
        var title;
        var message;
        if (count) {
            title = $decisionModal.attr(
                isApprove ? "data-title-approve-bulk" : "data-title-reject-bulk"
            ) || (isApprove ? "Approve assignments" : "Reject assignments");
            var eventName = $decisionModal.attr("data-event-name") || "";
            var bulkAttr = count === 1
                ? (isApprove ? "data-message-approve-bulk-one" : "data-message-reject-bulk-one")
                : (isApprove ? "data-message-approve-bulk" : "data-message-reject-bulk");
            var bulkFallback = count === 1
                ? (isApprove ? "Approve {count} user for {event}?" : "Reject {count} user for {event}?")
                : (isApprove ? "Approve {count} users for {event}?" : "Reject {count} users for {event}?");
            var bulkTmpl = $decisionModal.attr(bulkAttr) || bulkFallback;
            message = bulkTmpl
                .replace("{count}", String(count))
                .replace("{event}", eventName);
        } else {
            title = $decisionModal.attr(
                isApprove ? "data-title-approve" : "data-title-reject"
            ) || (isApprove ? "Approve assignment" : "Reject assignment");
            if (account || group) {
                var tmpl = $decisionModal.attr(
                    isApprove ? "data-message-approve" : "data-message-reject"
                ) || (isApprove ? "Approve {account} for {group}?" : "Reject {account} for {group}?");
                message = tmpl
                    .replace("{account}", account)
                    .replace("{group}", group);
            } else {
                message = $decisionModal.attr(
                    isApprove ? "data-message-approve-fallback" : "data-message-reject-fallback"
                ) || (isApprove ? "Approve this assignment?" : "Reject this assignment?");
            }
        }
        return {
            title: title,
            message: message,
            icon: isApprove ? "fa-check-circle" : "fa-times-circle",
        };
    }

    function openDecisionModal(decision, formId, copy, prepare) {
        if (!$decisionModal.length) {
            if (window.confirm(copy.message)) {
                if (typeof prepare === "function") {
                    prepare();
                }
                document.getElementById(formId).submit();
            }
            return;
        }
        decisionFormId = formId;
        decisionPrepare = prepare || null;
        $decisionModal.find("#dgm-decision-modal-title").text(copy.title);
        $decisionModal.find(".dgm-decision-modal-message").text(copy.message);
        $decisionModal.find(".dgm-decision-modal-icon")
            .removeClass("dgm-decision-approve dgm-decision-reject")
            .addClass(decision === "approve" ? "dgm-decision-approve" : "dgm-decision-reject")
            .find("i.fa")
            .removeClass("fa-check-circle fa-times-circle")
            .addClass(copy.icon);
        $decisionModal.find(".dgm-decision-confirm").addClass("hidden");
        $decisionModal.find(".dgm-decision-confirm-" + decision).removeClass("hidden");
        $decisionModal.modal("show");
    }

    $(document).on("click", "button[data-dgm-decision]", function (e) {
        e.preventDefault();
        var decision = $(this).attr("data-dgm-decision");
        var formId = $(this).attr("data-dgm-form");
        var account = $(this).attr("data-dgm-account") || "";
        var group = $(this).attr("data-dgm-group") || "";
        if (!formId || (decision !== "approve" && decision !== "reject")) {
            return;
        }
        openDecisionModal(decision, formId, decisionCopy(decision, {
            account: account,
            group: group,
        }));
    });

    function updateBulkToolbar() {
        var $checks = $(".dgm-slot-check");
        if (!$checks.length) {
            return;
        }
        var checked = $checks.filter(":checked").length;
        var total = $checks.length;
        $("[data-dgm-bulk-decision]").prop("disabled", checked === 0);
        var $selectAll = $("#dgm-select-all");
        if ($selectAll.length) {
            $selectAll.prop("checked", total > 0 && checked === total);
            $selectAll.prop("indeterminate", checked > 0 && checked < total);
        }
    }

    $(document).on("change", "#dgm-select-all", function () {
        $(".dgm-slot-check").prop("checked", this.checked);
        updateBulkToolbar();
    });

    $(document).on("change", ".dgm-slot-check", function () {
        updateBulkToolbar();
    });

    $(document).on("click", "button[data-dgm-bulk-decision]", function (e) {
        e.preventDefault();
        var decision = $(this).attr("data-dgm-bulk-decision");
        var formId = $(this).attr("data-dgm-form");
        var count = $(".dgm-slot-check:checked").length;
        if (!formId || !count || (decision !== "approve" && decision !== "reject")) {
            return;
        }
        openDecisionModal(
            decision,
            formId,
            decisionCopy(decision, {count: count}),
            function () {
                $("#dgm-bulk-action").val(decision);
            }
        );
    });

    updateBulkToolbar();

    $decisionModal.on("click", ".dgm-decision-confirm", function (e) {
        e.preventDefault();
        var form = decisionFormId ? document.getElementById(decisionFormId) : null;
        var prepare = decisionPrepare;
        decisionFormId = null;
        decisionPrepare = null;
        $decisionModal.modal("hide");
        if (typeof prepare === "function") {
            prepare();
        }
        if (form) {
            form.submit();
        }
    });

    $decisionModal.on("hidden.bs.modal", function () {
        decisionFormId = null;
        decisionPrepare = null;
    });

    $(document).on("click", "[data-dgm-slot-edit-toggle]", function (e) {
        e.preventDefault();
        var $row = $(this).closest(".dgm-slot-row");
        $row.find(".dgm-slot-display").addClass("hidden");
        $row.find(".dgm-slot-edit").removeClass("hidden");
        $row.find('.dgm-slot-edit[name="name"]').trigger("focus");
    });

    $(document).on("click", "[data-dgm-slot-edit-cancel]", function (e) {
        e.preventDefault();
        var $row = $(this).closest(".dgm-slot-row");
        $row.find(".dgm-slot-edit").each(function () {
            var $input = $(this);
            if ($input.is("input")) {
                $input.val($input.prop("defaultValue"));
            }
        });
        $row.find(".dgm-slot-edit").addClass("hidden");
        $row.find(".dgm-slot-display").removeClass("hidden");
    });

    var $setLeaderModal = $("#dgm-set-leader-modal");
    var $setLeaderForm = $("#dgm-set-leader-form");
    var $setLeaderSelect = $setLeaderForm.find('select[name="leader"]');
    var $setLeaderReserve = $setLeaderForm.find(".dgm-set-leader-reserve");
    var $setLeaderReserveInput = $setLeaderForm.find('input[name="reserve_leader_slot"]');
    var $setLeaderInfo = $setLeaderModal.find(".dgm-set-leader-info");
    var $setLeaderSubmit = $setLeaderModal.find(".dgm-set-leader-submit");
    var setLeaderPendingMeta = null;

    function loadSetLeaderMeta() {
        var el = document.getElementById("dgm-set-leader-meta");
        if (!el) {
            return {};
        }
        try {
            return JSON.parse(el.textContent || "{}") || {};
        } catch (err) {
            return {};
        }
    }

    function destroySetLeaderSelect2() {
        if ($setLeaderSelect.data("select2")) {
            $setLeaderSelect.select2("destroy");
        }
        $setLeaderSelect.val(null).empty();
    }

    function initSetLeaderSelect2(meta) {
        if (!$setLeaderSelect.length) {
            return;
        }
        destroySetLeaderSelect2();

        var full = !meta || meta.slots_remaining < 1;
        var slotCustomers = (meta && meta.slot_customers) || [];
        var common = {
            theme: "bootstrap",
            allowClear: false,
            width: "100%",
            language: $("body").attr("data-select2-locale"),
            dropdownParent: $setLeaderModal,
        };

        if (full) {
            $setLeaderSelect.select2($.extend({}, common, {
                data: slotCustomers,
                placeholder: $setLeaderModal.attr("data-placeholder-full") || "",
            }));
        } else {
            $setLeaderSelect.select2($.extend({}, common, {
                delay: 100,
                placeholder: $setLeaderModal.attr("data-placeholder-open") || "",
                ajax: {
                    url: $setLeaderSelect.attr("data-select2-url"),
                    data: function (params) {
                        return {
                            query: params.term,
                            page: params.page || 1
                        };
                    }
                }
            }));
        }
    }

    function configureSetLeaderModal(meta) {
        var full = !meta || meta.slots_remaining < 1;
        var slotCustomers = (meta && meta.slot_customers) || [];
        var info;
        var canSubmit = true;

        if (full && !slotCustomers.length) {
            info = $setLeaderModal.attr("data-info-full-empty") || "";
            canSubmit = false;
        } else if (full) {
            info = $setLeaderModal.attr("data-info-full") || "";
        } else {
            info = $setLeaderModal.attr("data-info-open") || "";
        }

        $setLeaderInfo.text(info).toggleClass("hidden", !info);
        $setLeaderReserve.toggleClass("hidden", full);
        $setLeaderReserveInput.prop("checked", !full);
        $setLeaderSubmit.prop("disabled", !canSubmit);
    }

    $(document).on("click", "button[data-dgm-set-leader]", function (e) {
        e.preventDefault();
        if (!$setLeaderModal.length) {
            return;
        }
        var url = $(this).attr("data-dgm-set-leader-url");
        var groupPk = String($(this).attr("data-dgm-group-pk") || "");
        var groupName = $(this).attr("data-dgm-group-name") || "";
        if (!url) {
            return;
        }
        var allMeta = loadSetLeaderMeta();
        setLeaderPendingMeta = allMeta[groupPk] || {slots_remaining: 0, slot_customers: []};
        $setLeaderForm.attr("action", url);
        $setLeaderModal.find(".dgm-set-leader-group-name").text(groupName ? "– " + groupName : "");
        configureSetLeaderModal(setLeaderPendingMeta);
        $setLeaderModal.modal("show");
    });

    $setLeaderModal.on("shown.bs.modal", function () {
        initSetLeaderSelect2(setLeaderPendingMeta);
        $setLeaderSelect.trigger("focus");
    });

    $setLeaderModal.on("hidden.bs.modal", function () {
        destroySetLeaderSelect2();
        setLeaderPendingMeta = null;
        $setLeaderForm.attr("action", "");
        $setLeaderSubmit.prop("disabled", false);
        $setLeaderReserve.removeClass("hidden");
        $setLeaderReserveInput.prop("checked", true);
    });

    var $slotAddEmailModal = $("#dgm-slot-add-email-modal");
    var $slotAddEmailForm = $("#dgm-slot-add-email-form");
    var $slotAddAccountModal = $("#dgm-slot-add-account-modal");
    var $slotAddAccountForm = $("#dgm-slot-add-account-form");
    var $slotAddCustomerSelect = $slotAddAccountForm.find('select[name="customer"]');

    function destroySlotAddCustomerSelect2() {
        if ($slotAddCustomerSelect.data("select2")) {
            $slotAddCustomerSelect.select2("destroy");
        }
        $slotAddCustomerSelect.val(null).empty();
    }

    function initSlotAddCustomerSelect2() {
        if (!$slotAddCustomerSelect.length) {
            return;
        }
        destroySlotAddCustomerSelect2();
        $slotAddCustomerSelect.select2({
            theme: "bootstrap",
            delay: 100,
            allowClear: false,
            width: "100%",
            language: $("body").attr("data-select2-locale"),
            dropdownParent: $slotAddAccountModal,
            placeholder: $slotAddAccountModal.attr("data-placeholder") || "",
            ajax: {
                url: $slotAddCustomerSelect.attr("data-select2-url"),
                data: function (params) {
                    return {
                        query: params.term,
                        page: params.page || 1
                    };
                }
            }
        });
    }

    function openSlotAddModal(kind, url, groupName, nextUrl) {
        var $modal = kind === "account" ? $slotAddAccountModal : $slotAddEmailModal;
        var $form = kind === "account" ? $slotAddAccountForm : $slotAddEmailForm;
        if (!$modal.length || !url) {
            return;
        }
        $form.attr("action", url);
        $form.find('input[name="next"]').val(nextUrl || "");
        $modal.find(".dgm-slot-add-group-name").text(groupName ? "– " + groupName : "");
        $modal.modal("show");
    }

    $(document).on("click", "button[data-dgm-slot-add]", function (e) {
        e.preventDefault();
        openSlotAddModal(
            $(this).attr("data-dgm-slot-add"),
            $(this).attr("data-dgm-submit-url"),
            $(this).attr("data-dgm-group-name") || "",
            $(this).attr("data-dgm-next") || ""
        );
    });

    $slotAddAccountModal.on("shown.bs.modal", function () {
        initSlotAddCustomerSelect2();
        $slotAddCustomerSelect.trigger("focus");
    });

    $slotAddAccountModal.on("hidden.bs.modal", function () {
        destroySlotAddCustomerSelect2();
        $slotAddAccountForm.attr("action", "");
        $slotAddAccountForm.find('input[name="next"]').val("");
    });

    $slotAddEmailModal.on("shown.bs.modal", function () {
        $slotAddEmailForm.find('input[name="name"]').trigger("focus");
    });

    $slotAddEmailModal.on("hidden.bs.modal", function () {
        $slotAddEmailForm.attr("action", "");
        $slotAddEmailForm.find('input[name="next"]').val("");
        $slotAddEmailForm.find('input[name="name"], input[name="email"]').val("");
    });
});
