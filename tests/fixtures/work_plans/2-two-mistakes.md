---
record: plan
title: Rehearsal plan
owner: Ana Ruiz
audience: Ana and Ben, and any coding agent they use
limits: One choir of about 40 people. Not valid for a second choir or for members under 16.
size: product
status: draft
decided_on:
review_by:
aligned_with: ISO/IEC/IEEE 12207 life cycle processes, cut to one page
---

# Rehearsal: plan

## Idea

> I run a choir of 40 people. every week I don't know who comes until they
> are there, and sometimes there are no tenors. I want something simple where
> they say yes or no from their phone and I see it. Ben can help, he codes

## People

| Role | Person |
| --- | --- |
| Sponsor | Ana Ruiz |
| Product | Ana Ruiz |
| Architecture | Ben Okafor |
| Engineering | Ben Okafor |
| Security | Ben Okafor |
| Law | Ana Ruiz |

## Decisions

| # | Question | Recommended | Role | Answer | Answered by | Answered on |
| --- | --- | --- | --- | --- | --- | --- |
| D1 | May members under 16 use it? | No, until a specialist confirmed what their consent needs | Law | Not for now. Two are 15, I will keep asking them myself | Ana Ruiz | 2027-01-04 |
| D2 | Should members sign in, or is a private link for each person enough? | A private link: nobody has to remember a password | Security | Private link, and Ana can replace a lost one | Ben Okafor | 2027-01-04 |
| D3 | How will you know after two months that it was worth it? |  | Sponsor | If I know by Wednesday evening who comes, for 8 rehearsals out of 10 | Ana Ruiz | 2027-01-04 |
| D4 | Who pays if hosting stops being free, and up to how much a month? | Ana, up to 5 euros | Sponsor | 5 euros is fine | Ben Okafor | 2027-01-05 |

## Assumptions

| # | Assumption | If it is wrong |
| --- | --- | --- |
| A1 | An answer can change until the rehearsal starts | One rule to change |
| A2 | Members see how many people come per voice, not who | Medium: members were told otherwise |
| A3 | A web page is enough, no app to install | High: a second product |
| A4 | English only | Low: texts are in one file |

## Coverage

| Area | When | Where or why |
| --- | --- | --- |
| Direction | Now | direction.md, D3 |
| Requirements | Now | B1, B3, B4 |
| Architecture | Now | B2 |
| Design and accessibility | Now | B3: works on a phone, by keyboard and with a screen reader |
| Security | Now | D2, B5 |
| Privacy and law | Now | obligations.md, D1, B6 |
| Testing | Now | B1: every item brings its own check |
| Delivery | Now | B7 |
| Operations | Later | Once members use it: an alert when the page is down, a weekly copy of the data |
| Onboarding and support | Now | B8 |
| Launch | Not needed | Ana tells the choir at a rehearsal |
| Roadmap | Later | Two months after the first rehearsal, with the answer to D3 |
| Maintenance | Later | Once it is online: Ben updates it once a month |
| Retirement | Later | If D3 is not met: Ana downloads the list, then everything is deleted |

## Backlog

| # | Outcome | Check | Needs | Touches | Taken by | State |
| --- | --- | --- | --- | --- | --- | --- |
| B1 | Ana sees who comes to the next rehearsal, counted per voice | `python3 -m unittest tests.test_attendance` | - | attendance/, tests/test_attendance.py | Ben Okafor | Done |
| B2 | Answers are still there after a restart | `python3 -m unittest tests.test_storage` | B1 | storage/, tests/test_storage.py | Ben Okafor | Doing |
| B3 | A member answers yes or no from a phone in under ten seconds | By hand: Ana tries it with two members | B1, D2 | web/ |  | Todo |
| B4 | A member changes their answer until the rehearsal starts | `python3 -m unittest tests.test_changes` | B1 | attendance/, storage/, tests/test_changes.py | Coding agent | Doing |
| B5 | One member's link never opens another member's answer | `python3 -m unittest tests.test_links` | D2 | links/, tests/test_links.py |  | Todo |
| B6 | Members read what is kept about them, and can have it deleted | By hand: Ana reads the page, a specialist confirms the text | D1 | privacy/ |  | Todo |
| B7 | A change reaches members with one command, and another undoes it | By hand: Ben does both on a test copy | B2, B3, B5, D4 | deploy/ |  | Todo |
| B8 | A new member gives a first answer without help | By hand: Ana watches one new member | B7, B6 | web/help/ |  | Todo |

## Evidence

- Ana's message, quoted under Idea, supports the problem, the size of the choir and Ben's role.
- Assumption: every member has a phone with a browser. Nobody asked them.
