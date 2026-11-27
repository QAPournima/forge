# QualityHub mobile runs: design

Date: 2026-11-13
Status: approved by Pournima on 2026-11-13. Implementation is in /Users/pournima/Documents/FDE_QualityHub only.

## Problem

QualityHub can run the web canary from Slack. The catalog already names mobile scenarios in `mobile-automation-py`, and those scenarios have no runner. A phone plugged into this laptop can run them. GitLab CI cannot see a USB phone.

Storefront messaging on the phone follows the same user journey as the web scenarios. The taps and screens are the mobile ones.

## Goals

- A Slack form run can select iOS or Android and run the existing Behave scenarios on the phone plugged into this laptop.
- `qualityhub validate` can run one platform for one Storefront ticket or MR. Rows the Behave catalog already covers run as those scenarios. Other rows become AI scenarios that call the mobile suite's page objects.
- Every mobile run installs the current staging build, then signs in through the mobile suite.
- Results use the same Slack thread and live page as a web run, with a device screenshot and a screen recording.

## Non-goals

- A QualityHub MCP. That is a separate spec, after this one.
- Running a phone from GitLab CI.
- A shared lab Mac, or a run on someone else's laptop.
- Installing an MR build. Every mobile run installs the current staging build.
- Desktop. Storefront still lists it. It stays "Not configured yet" and is skipped.
- Overview or Settings Hub on a phone.
- Socket Mode. The phone check stays on the start page for the form, and in the thread for validate.

## Decisions

| Topic | Decision |
|---|---|
| First spec | Mobile only. The MCP spec comes after this one is implemented. |
| Existing scenarios | Behave in `mobile-automation-py`, using the tags already in `qualityhub/catalog.yaml`. |
| AI scenarios | Python in the canary. They call that platform's page objects for navigation and assert the same outcome as the web flow. |
| Device | This laptop. One phone. iOS and Android share one slot. A second mobile request waits. |
| Web and mobile together | A web GitLab job and a mobile job may run at the same time. |
| Form platforms | Storefront offers Web, iOS, Android, and Desktop. Overview and Settings Hub offer Web only. |
| Wrong phone | The start page (form) or the thread (validate) refuses the request. Nothing is queued. The message names the phone that is plugged in. |
| Web plus the wrong phone | The whole submit is refused. Web is not queued either. |
| Unsupported platform | A phone selected for Overview or Settings Hub is Skipped. Web still runs. |
| Validate platform | Named in the message: `qualityhub validate MES-5235 ios`. If it is missing, the thread asks and does not start. |
| Validate application | If the message does not name it, the thread asks and does not start. A phone is kept only for Storefront. |
| Validate scope | Only the selected platform runs. |
| Install | Every mobile run installs the current staging build. Android from Firebase App Distribution. iOS from Bitrise. |
| Login | The mobile suite's users DB. Behave features keep their own login steps. An AI scenario is signed in with the account key that area already uses, before the scenario starts. |
| Coverage | All Storefront messaging flows. The journey matches the web scenario. Navigation uses the mobile page objects. |
| Agent | After an AI scenario fails twice, the agent takes over the same Appium session for up to 5 minutes. |
| AI limits | 90 seconds and one retry per scenario. The validate budget stays $9. Remaining rows are Skipped when it is reached. |

## Architecture

```
Slack form                         qualityhub validate MES-5235 ios
    │                                          │
    ▼                                          ▼
start page                              thread gate
refuse if the phone is wrong            ask if platform or application is missing
skip a phone the app does not support   refuse if the phone is wrong
    │                                   skip a phone outside Storefront
    ▼                                          │
web job → existing GitLab queue                │
mobile job → phone slot (one at a time)        │
    │                                          │
    ▼                                          ▼
phone session: detect → install staging build → hand the phone to the job
    │                                          │
    ├─ catalog job: Behave tags                ├─ plan job (no phone)
    │                                          ├─ matching Behave tags
    │                                          └─ AI scenarios via page objects
    │                                                 └─ agent after a second failure
    ▼
live page + Slack thread
screenshot and screen recording on each scenario
```

Web stays on GitLab. The phone session runs only on this laptop.

## Components

### 1. Phone session

Lives in the QualityHub process on this laptop. It is the only owner of the phone.

- Detects the plugged-in phone with `adb` for Android and Xcode for iOS.
- Installs the current staging build through the mobile suite's existing Firebase and Bitrise selection. Android uses Firebase. iOS uses Bitrise. The download credentials stay in the environment that suite already uses.
- Holds the device slot until the job reaches a terminal state.
- A second mobile job stays Queued. A web job does not take this slot.

### 2. Form gate

Extends the existing start page. The Run button still opens that page.

- Storefront shows Web, iOS, Android, and Desktop. iOS and Android replace the single Mobile checkbox, so the page can tell which phone was requested.
- Overview and Settings Hub show Web only, matching `APPLICATIONS` in `qualityhub/src/ondemand/catalog.py`. Slack omits the phone checkboxes for those applications. It cannot grey a checkbox out.
- Desktop stays visible for Storefront and stays "Not configured yet". Selecting it skips Desktop.
- If the selected phone is not the one plugged in, the page explains which phone is connected and creates no request.
- If Web is ticked together with the wrong phone, the page refuses the whole submit. Nothing is queued.

### 3. Validate gate

Extends the Slack thread for `qualityhub validate`.

- The platform is the last word when it is `ios` or `android`. `web` is allowed and uses the existing web path.
- A missing platform or a missing application gets one question in the thread. The run does not start.
- The run executes only the platform that was named.
- Overview or Settings Hub with `ios` or `android` skips the phone and says mobile is only for Storefront. No web scenarios are added.
- A named phone that is not plugged in is refused in the thread. Nothing is queued.

### 4. Catalog job

Runs after the phone session has installed the build.

- Executes Behave with the tag selection already stored for that area and platform. Messaging on mobile uses `@messaging`.
- Leaves login inside the feature steps. Those steps already call the users DB, for example `MESSAGE_AVATAR` and `MMS_MESSAGE_MOBILE`.
- Sets `PLATFORM` to `ios` or `android` and `ENVIRONMENT` to `staging`.

### 5. AI job

Runs in the canary, after the plan job, only for a Storefront phone validate.

- The plan job does not need the phone. It writes the same kind of rows as a web validate.
- A row whose journey is already covered by a Behave tag runs as that catalog scenario.
- Any other row becomes one Python scenario in the canary. The scenario calls page objects from `page_objects/ios/` or `page_objects/android/` for the selected platform. It asserts the same outcome as the matching web flow.
- The runner signs in with `login_and_allow_permission` and the account key that area's Behave feature uses, before the scenario. An area with more than one key requires the plan row to name the key. A row with no key is Skipped.
- Each scenario gets 90 seconds and one retry.
- A safety check rejects a scenario that contains a secret, that taps with raw locators, that imports the other platform's page objects, or that returns without an assertion.

### 6. Device agent

Used only after an AI scenario has failed twice.

- Takes over the same Appium session.
- Reads a screenshot and the element tree. It may call the same page objects.
- Has 5 minutes. It then marks the scenario Passed or Failed, with evidence.
- If it cannot finish, the scenario is Skipped with the reason.

### 7. Report adapter

Behave and AI scenarios both emit the result shape the live page already renders.

- Each scenario adds a device screenshot and a screen recording.
- The Slack card and `/r/<QH-id>` stay the pages a web run already uses.

## Data flow

1. The form or the validate message produces an application and a platform.
2. The gate either refuses the request, skips an unsupported platform, or creates a job.
3. A web job enters the existing GitLab queue.
4. A mobile job enters the phone slot.
5. The phone session detects the device and installs the staging build.
6. A catalog job runs Behave. A validate job runs the plan, then the matching Behave tags, then the AI scenarios.
7. The report adapter publishes the live page and the thread card.

## Failure rules

A job that did not run is Failed or Skipped, with a reason. It is never Passed.

- Wrong phone, or no phone: no request is created.
- Phone on Overview or Settings Hub: that platform is Skipped. Web still runs when the form selected it.
- Validate with no platform or application: the thread asks, and the run does not start.
- Install or login fails: the mobile job is Failed. No scenario is Passed.
- The phone unplugs during a scenario: finished scenarios keep their results. The scenario in progress is Failed.
- A second mobile job stays Queued until the phone is free.
- A Behave failure is Failed, with the suite's screenshot and recording.
- An AI scenario that fails twice goes to the agent. The agent marks it Passed or Failed with evidence.
- A blocked agent, a missing account key, or missing test data skips that row only. The other rows still run.
- When the $9 validate budget is reached, remaining rows are Skipped.
- Cancel is unchanged. Only the requester can cancel. A queued mobile job leaves the queue. A running job stops after the current scenario and keeps the results it already has.
- The parent request is Passed only when every job passed. One failed job and one passed job is Partially Passed.

## Testing

Unit tests use a fake phone detector and a fake installer. They do not need a phone.

- Storefront offers Web, iOS, Android, and Desktop. Overview and Settings Hub offer Web only.
- The start page creates no request when the selected phone is not plugged in, and the page names the phone that is.
- Web ticked with the wrong phone creates no request.
- A phone on Overview or Settings Hub is Skipped, and Web is still queued.
- Validate asks for a missing platform or application and does not start. It queues only the named platform.
- A second mobile job stays Queued while the first holds the phone. A web job can be running at the same time.
- A failed install or login fails the mobile job, and no scenario is Passed.
- An AI scenario that fails twice is handed to the agent. A blocked row or a budget stop is Skipped.
- The parent is Partially Passed when one job failed and another passed.
- A generated scenario must call that platform's page objects, must assert an outcome, and must not contain a secret or a raw locator.

One live check on this laptop, after those tests pass: install the staging build, sign in, run one existing Behave messaging scenario, then one AI scenario through the page objects, and confirm the live page shows the screenshot and the recording.

## Where the code lives

- Gates, phone session, catalog job, and report adapter: `qualityhub/src/ondemand/` in this repo.
- AI scenario generator, safety check, and agent: `src/ticket_ci/` in this repo.
- Behave features, page objects, login, and the Firebase/Bitrise install: the `mobile-automation-py` checkout named by `MOBILE_SUITE_DIR`.
