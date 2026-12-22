/** @odoo-module **/

import { Component, onMounted, onWillStart, onWillUnmount, useState } from "@odoo/owl";
import { browser } from "@web/core/browser/browser";
import { deserializeDateTime, formatDateTime } from "@web/core/l10n/dates";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { sprintf } from "@web/core/utils/strings";
import { formatFloat, formatInteger } from "@web/views/fields/formatters";
import { Layout } from "@web/search/layout";
import { useSetupAction } from "@web/webclient/actions/action_hook";
import { standardActionServiceProps } from "@web/webclient/actions/action_service";

const REFRESH_DELAY = 3000; // ms, while an audit is running
const ACTIVE_STATES = ["queued", "running"];

export class AuditDashboard extends Component {
    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.router = useService("router");
        this.state = useState({ runs: [], run: false });
        this.runId = this._initialRunId();
        useSetupAction({ getLocalState: () => ({ runId: this.runId }) });
        onWillStart(() => this.load());
        onMounted(() => {
            // After the action service wrote its own keys, so that reloading
            // the page shows the same audit again
            this.urlTimer = browser.setTimeout(() => this._updateUrl(), 100);
        });
        onWillUnmount(() => {
            this.destroyed = true;
            browser.clearTimeout(this.timer);
            browser.clearTimeout(this.urlTimer);
        });
    }

    _initialRunId() {
        const params = this.props.action.params || {};
        const fromUrl = parseInt(this.router.current.hash.run_id);
        return this.props.state?.runId || params.run_id || fromUrl || false;
    }

    _updateUrl() {
        if (this.runId && !this.destroyed) {
            this.router.replaceState({ run_id: this.runId });
        }
    }

    // ------------------------------------------------------------------
    // data
    // ------------------------------------------------------------------
    async load() {
        browser.clearTimeout(this.timer);
        const asked = this.runId;
        const data = await this.orm.call("migration.audit.run", "get_dashboard_data", [asked]);
        if (this.destroyed || asked !== this.runId) {
            return; // left the page, or picked another audit meanwhile
        }
        Object.assign(this.state, data);
        this.runId = data.run ? data.run.id : false;
        if (data.run && ACTIVE_STATES.includes(data.run.state)) {
            this.timer = browser.setTimeout(() => this.load(), REFRESH_DELAY);
        }
    }

    async onSelectRun(ev) {
        this.runId = parseInt(ev.target.value);
        this._updateUrl();
        await this.load();
    }

    // ------------------------------------------------------------------
    // display
    // ------------------------------------------------------------------
    get run() {
        return this.state.run;
    }

    get isActive() {
        return ACTIVE_STATES.includes(this.run.state);
    }

    get showResults() {
        return this.run.checked > 0 || this.run.errors > 0 || this.run.warnings > 0;
    }

    get verdict() {
        const { state, errors, warnings, checked } = this.run;
        const number = (value) => formatInteger(value);
        if (this.isActive) {
            return { tone: "neutral", title: _t("Audit in progress"),
                     text: _t("Results appear here as each model is finished.") };
        }
        if (state === "draft") {
            return { tone: "neutral", title: _t("Not started yet"),
                     text: _t("Open the audit to start it.") };
        }
        if (state === "failed") {
            return { tone: "error", title: _t("The audit failed"),
                     text: _t("Open the audit and read its log to see why.") };
        }
        if (state === "cancelled") {
            return { tone: "neutral", title: _t("Audit cancelled"),
                     text: _t("The results below are incomplete.") };
        }
        if (errors) {
            return { tone: "error",
                     title: errors === 1 ? _t("1 error to fix") :
                         sprintf(_t("%s errors to fix"), number(errors)),
                     text: _t("Fix or explain every error before going live.") };
        }
        if (warnings) {
            return { tone: "warning",
                     title: warnings === 1 ? _t("1 warning to review") :
                         sprintf(_t("%s warnings to review"), number(warnings)),
                     text: _t("No error found. Check that each warning is expected.") };
        }
        if (!checked) {
            return { tone: "neutral", title: _t("Nothing was compared"),
                     text: _t("The profile matched no record of the old database.") };
        }
        return { tone: "success", title: _t("No difference found"),
                 text: _t("Everything that was checked matches the old database.") };
    }

    get verdictIcon() {
        return { error: "fa-times-circle", warning: "fa-exclamation-triangle",
                 success: "fa-check-circle", neutral: "fa-clock-o" }[this.verdict.tone];
    }

    /** Checks that found something first; the others are only named. */
    get checksWithIssues() {
        return this.run.checks
            .filter((c) => c.error || c.warning)
            .sort((a, b) => b.error - a.error || b.warning - a.warning);
    }

    get maxArea() {
        return Math.max(1, ...this.run.areas.map((a) => a.errors + a.warnings));
    }

    get maxCheck() {
        return Math.max(1, ...this.run.checks.map((c) => c.error + c.warning));
    }

    /** A missing record has its own name as old value: do not repeat it. */
    showValues(issue) {
        return Boolean(issue.new_value || (issue.old_value && issue.old_value !== issue.record));
    }

    width(count, max) {
        return `width: ${(100 * count) / max}%`;
    }

    barTitle(label, errors, warnings) {
        return sprintf(_t("%s: %s errors, %s warnings"), label,
                       formatInteger(errors), formatInteger(warnings));
    }

    integer(value) {
        return formatInteger(value);
    }

    score(value) {
        // The server sends null when nothing was checked
        return value === null || value === false ? "–" :
            `${formatFloat(value, { digits: [16, 1] })} %`;
    }

    /** "16.0.1.3" and "17.0-20260908" are shown as 16.0 and 17.0. */
    version(value) {
        return (value || "").match(/\d+\.\d+/)?.[0] || value;
    }

    date(value) {
        return value ? formatDateTime(deserializeDateTime(value)) : "";
    }

    // ------------------------------------------------------------------
    // drill-down
    // ------------------------------------------------------------------
    openFindings(title, domain, context = {}) {
        this.action.doAction({
            type: "ir.actions.act_window",
            name: title,
            res_model: "migration.audit.result",
            views: [[false, "list"], [false, "form"], [false, "pivot"]],
            domain: [["run_id", "=", this.run.id], ...domain],
            context: { hide_run: true, ...context },
        });
    }

    openIssues() {
        this.openFindings(_t("Errors and warnings"),
                          [["severity", "in", ["error", "warning"]]],
                          { search_default_group_area: 1 });
    }

    openSeverity(severity) {
        this.openFindings(severity === "error" ? _t("Errors") : _t("Warnings"),
                          [["severity", "=", severity]]);
    }

    openArea(area) {
        this.openFindings(area.label, [
            ["area", "=", area.area], ["severity", "in", ["error", "warning"]]]);
    }

    openCheck(check) {
        this.openFindings(check.label, [
            ["check_type", "=", check.check], ["severity", "in", ["error", "warning"]]]);
    }

    async openRecord(issue) {
        this.action.doAction(
            await this.orm.call("migration.audit.result", "action_open_record", [[issue.id]]));
    }

    openRun() {
        this.action.doAction({
            type: "ir.actions.act_window",
            res_model: "migration.audit.run",
            res_id: this.run.id,
            views: [[false, "form"]],
        });
    }

    openRuns() {
        this.action.doAction("migration_auditor.action_audit_run");
    }

    printPdf() {
        this.action.doAction("migration_auditor.action_report_audit_run", {
            additionalContext: { active_ids: [this.run.id] },
        });
    }

    exportXlsx() {
        this.action.doAction({
            type: "ir.actions.act_url", target: "self",
            url: `/migration_auditor/run/${this.run.id}/xlsx`,
        });
    }
}

AuditDashboard.template = "migration_auditor.Dashboard";
AuditDashboard.components = { Layout };
AuditDashboard.props = { ...standardActionServiceProps };

registry.category("actions").add("migration_auditor.dashboard", AuditDashboard);
