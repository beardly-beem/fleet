---
name: weekly_priority_dashboard
description: Generate an interactive HTML dashboard visualizing your book of business prioritized by risk, with automatic anonymization for demo use and Linear issue tracking for action items.
example_prompt: "Build me a priority dashboard for my book of business this week"
---

## When to Use

Use this skill when the user wants to:
- Visualize their book of business for weekly planning
- Generate a priority-ranked view of their accounts by risk
- Create a demo-ready dashboard with anonymized customer data
- Track open action items from their account review in Linear

## Execution Steps

### Step 1: Gather Account Data

Pull the user's full book of business from all available data sources. Collect the following for every account:

- **Account details**: account name, industry, ARR/deal size, renewal date, contract status
- **Health metrics**: account health score, risk score, risk category (At Risk, Needs Attention, Healthy), health score trend (improving, stable, declining)
- **Activity data**: count of Salesforce activities (calls, emails, meetings, tasks), date of last engagement, days since last touch
- **Next steps**: any logged next steps, follow-up tasks, or open action items
- **Contacts**: key contacts associated with the account (name, role, last contacted)
- **Open opportunities**: stage, amount, close date, probability
- **Call transcripts**: search for all recent calls related to each account and summarize key themes
- **Conversations and emails**: pull relevant internal discussions, customer threads, and email history

If the user specifies a scope in their prompt (e.g., "next 14 days", "renewals this quarter", "at-risk accounts only"), filter accordingly. Otherwise, pull the full book of business.

If the user has no accounts, inform them and stop.

### Step 2: Prioritize and Rank

Rank all accounts using a weighted priority score. Risk score is the primary factor. Apply the following weighting:

| Factor | Weight | Logic |
|--------|--------|-------|
| Risk score | 35% | Higher risk = higher priority |
| Renewal date proximity | 20% | Closer renewal = higher priority |
| Health score trajectory | 15% | Declining trajectory = higher priority |
| Days since last engagement | 12% | More days without engagement = higher priority |
| ARR / Deal size | 10% | Larger deals = higher priority |
| Overdue next steps | 8% | More overdue items = higher priority |

Assign each account a final priority rank (1 = highest priority).

### Step 3: Generate the HTML Dashboard

Build a single, self-contained HTML file with all CSS and JavaScript inline. No external dependencies -- the file must work when opened directly in a browser with no internet connection.

#### Summary Cards (top of page)
Display these metrics prominently at the top:
- Total accounts in book of business
- Number of accounts At Risk
- Number of accounts Needs Attention
- Average health score across all accounts
- Total ARR at risk (sum of ARR for At Risk + Needs Attention accounts)
- Count of overdue next steps across all accounts

#### Charts Section
Include the following visualizations:
- **Risk distribution donut chart**: segments for At Risk, Needs Attention, Healthy with account counts
- **Health score histogram**: distribution of health scores across all accounts
- **Activity trend**: sparkline or bar chart showing Salesforce activity volume over the past 4-6 weeks
- **Priority quadrant scatter plot**: plot accounts by risk score (x-axis) vs. ARR (y-axis), colored by risk category

Use a clean, modern color palette:
- At Risk: red/coral tones
- Needs Attention: amber/orange tones
- Healthy: green/teal tones
- Neutral/background: slate grays, white

#### Sortable and Filterable Master Table
Below the charts, render a table with these columns:
- Priority rank
- Account name
- Health score (with color-coded badge)
- Risk score (with color-coded badge)
- Risk category
- ARR
- Renewal date
- Last engagement date
- SF activity count (last 30 days)
- Next steps (truncated, full text on hover/expand)

Table features:
- Click any column header to sort ascending/descending
- Filter input at the top for text search across account names
- Risk category toggle buttons (At Risk, Needs Attention, Healthy) to show/hide categories
- Row count indicator showing "Showing X of Y accounts"

#### Drill-Down Detail Panels
When a user clicks any row in the table, expand an inline detail panel below that row showing:
- Full contact list with roles and last contacted dates
- Recent Salesforce activities (last 10, with type, date, and summary)
- Call transcript summaries (key themes, action items mentioned)
- Open opportunities with stage, amount, close date
- Recommended actions based on the account's risk profile and recent activity patterns
- Health score trend (last 3-6 months if available)

#### Interactivity
- Smooth expand/collapse animations on drill-down panels
- Hover tooltips on chart elements showing exact values
- Responsive layout that works on both desktop and tablet-width screens
- A "Collapse All" button to close all open detail panels

### Step 4: Anonymize the Data

After the dashboard is fully built with real data, perform an anonymization pass. Replace all identifiable information with realistic fictional substitutes:

- **Account names**: Replace with plausible fictional company names (e.g., "Meridian Health Systems", "Volta Engineering Group", "Brightpath Logistics"). Maintain industry alignment where possible -- a healthcare customer gets a healthcare-sounding fictional name.
- **Contact names**: Replace with realistic fictional names. Maintain gender and cultural diversity in the generated names.
- **Dollar amounts (ARR, opportunity amounts)**: Randomize within the same order of magnitude. A $500K account becomes something between $350K-$650K. Preserve relative size relationships -- the largest account should still be the largest.
- **Dates**: Shift all dates by a consistent random offset (e.g., +/- 5-15 days) so relative timelines stay coherent. A renewal that was 30 days away should still be roughly 30 days away.
- **Email addresses and domains**: Replace with fictional domains matching the fictional company names.
- **Phone numbers**: Replace with fictional numbers.

Preserve all structural relationships: the number of accounts, risk distribution, activity patterns, and relative rankings should remain identical. The anonymized dashboard should tell the same story as the real one -- just with no identifiable data.

Add a small, subtle "Demo Data" watermark or badge in the dashboard header so it is clear this is anonymized.

### Step 5: Create Linear Issue for Action Items

After the dashboard is generated, create a tracking issue in Linear:

- **Team**: GTM
- **Status**: To Do
- **Label**: Demo
- **Title**: "Weekly Priority Dashboard - Open Action Items - [date]"
- **Description**: Include a brief summary of the dashboard results: total accounts reviewed, number at risk, number needing attention, and top 3-5 priority accounts (using anonymized names).

For each open action item identified across the accounts (e.g., follow-up calls needed, overdue next steps, renewal conversations to schedule, check-ins for declining health accounts), create a **sub-task** under the parent issue:
- Sub-task title: brief action description (e.g., "Schedule renewal check-in with [Anonymized Account Name]")
- Sub-task description: context on why this action is needed, relevant metrics, and suggested timing
- Sub-tasks inherit the parent's team, status, and label

Use the anonymized account and contact names in all Linear issues since this is for demo purposes.

Provide the URL of the parent Linear issue in the output.

### Step 6: Save and Deliver

- Save the HTML dashboard file locally and provide the file path to the user
- Provide the Linear issue URL
- Give a brief text summary: how many accounts were reviewed, the top 3 priority accounts (anonymized), and how many action items were tracked in Linear

## Output Format

1. **HTML file**: A single self-contained `.html` file saved locally. All styles and scripts inline. Opens in any modern browser.
2. **Linear issue**: Parent issue with sub-tasks in the GTM team, status To Do, label Demo.
3. **Text summary**: Brief recap of key findings and links.

## Rules and Constraints

- Always pull from ALL available data sources before generating the dashboard. Do not skip any source or make data gathering optional.
- Risk score must be the primary ranking factor in all views.
- The HTML file must be fully self-contained with zero external dependencies.
- Anonymization is mandatory -- never output a dashboard with real customer data in the final file.
- Keep the real data in memory only for analysis. The saved HTML file must contain only anonymized data.
- Linear sub-tasks must use anonymized names, not real account or contact names.
- If the user specifies a time scope, respect it. Otherwise default to the full book of business.
- The dashboard should load and render correctly with up to 200 accounts without performance issues.
