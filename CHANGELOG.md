# Changelog

## [1.7.5](https://github.com/coolguy1333/deskhand/compare/v1.7.4...v1.7.5) (2026-12-28)


### Bug Fixes

* keep an agent's screen permission across a restart ([487080b](https://github.com/coolguy1333/deskhand/commit/487080bbffb1ff84e0d698f9fd4e88f620d9293e))
* keep an agent's screen permission across a restart ([669d38b](https://github.com/coolguy1333/deskhand/commit/669d38b3b8a302631a9bf37b54a3342bf24cd57c))

## [1.7.4](https://github.com/coolguy1333/deskhand/compare/v1.7.3...v1.7.4) (2026-12-28)


### Bug Fixes

* treat runs with unchecked actions as finished ([0862ffd](https://github.com/coolguy1333/deskhand/commit/0862ffdf6160422063aa80c24ece1d50430afae9))
* treat runs with unchecked actions as finished ([cf9b195](https://github.com/coolguy1333/deskhand/commit/cf9b19543aba616e8e0118b9f59849f743a1f927))

## [1.7.3](https://github.com/coolguy1333/deskhand/compare/v1.7.2...v1.7.3) (2026-12-28)


### Bug Fixes

* give the focus back when a game takes it again a second later ([8c4cff3](https://github.com/coolguy1333/deskhand/commit/8c4cff3eab783b8e28631c65cda31ca14b9f00ad))
* give the focus back when a game takes it again a second later ([c1bd9d4](https://github.com/coolguy1333/deskhand/commit/c1bd9d4fb95fefdc8340ad76b2bb20eb04ea4189))

## [1.7.2](https://github.com/coolguy1333/deskhand/compare/v1.7.1...v1.7.2) (2026-12-28)


### Bug Fixes

* keep the pointer on the spot a moment after a click in a named window ([f2098a4](https://github.com/coolguy1333/deskhand/commit/f2098a419fa41d7391417c0ecebbc7f2dd9a76f7))
* keep the pointer on the spot a moment after a click in a named window ([222b893](https://github.com/coolguy1333/deskhand/commit/222b8931ec20a888b0af485a3099a5d685d765fb))

## [1.7.1](https://github.com/coolguy1333/deskhand/compare/v1.7.0...v1.7.1) (2026-12-28)


### Bug Fixes

* always put the user's pointer back where their hand left it ([bf600b9](https://github.com/coolguy1333/deskhand/commit/bf600b992fdede651bb8b3ac6edc8e7ba8ac056a))
* always put the user's pointer back where their hand left it ([b933729](https://github.com/coolguy1333/deskhand/commit/b93372984af079d7f0fa6d68e2e136d2a074ec06))

## [1.7.0](https://github.com/coolguy1333/deskhand/compare/v1.6.4...v1.7.0) (2026-12-28)


### Features

* check the window before a click and notice stuck agents ([71bcce6](https://github.com/coolguy1333/deskhand/commit/71bcce6e5c1baf0e73f1400936cc1119e0a76849))
* name the window a click is meant for with vc-screen --in ([7839a7d](https://github.com/coolguy1333/deskhand/commit/7839a7d32609f5ffba161c2a8a9a35bfbb4d351b))
* speak up when a silent agent waits for something that is gone ([b9caacf](https://github.com/coolguy1333/deskhand/commit/b9caacfa4eab16c3652ac45b0ef2e7125416fb87))


### Bug Fixes

* missed clicks, focus not given back, stopped subagents shown as running ([b811b6b](https://github.com/coolguy1333/deskhand/commit/b811b6b2c7ec6264ccd0feb4117e4084eebe9819))

## [1.6.4](https://github.com/coolguy1333/deskhand/compare/v1.6.3...v1.6.4) (2026-12-28)


### Bug Fixes

* do not offer closing windows for OBS ([d943cb3](https://github.com/coolguy1333/deskhand/commit/d943cb34a81f426fc1bab289bc78344b706da9cf))
* stop an agent's click from cutting into the user's typing ([41fe04c](https://github.com/coolguy1333/deskhand/commit/41fe04cb56c29a61a3ec2947419b278f438ce79c))
* stop an agent's click from cutting into the user's typing ([567304c](https://github.com/coolguy1333/deskhand/commit/567304cac0cefe9bb4365f6d5a98a27b2052af21))

## [1.6.3](https://github.com/coolguy1333/deskhand/compare/v1.6.2...v1.6.3) (2026-12-28)


### Bug Fixes

* a key press cut off half way no longer loops an agent ([fcecaaf](https://github.com/coolguy1333/deskhand/commit/fcecaaf8a8aa46222d1012721d0c0c05b32cde65))
* a key press cut off half way no longer loops an agent ([ef0cfc6](https://github.com/coolguy1333/deskhand/commit/ef0cfc6062d7bd94a352fe08d9bbe304e2ce7f23))

## [1.6.2](https://github.com/coolguy1333/deskhand/compare/v1.6.1...v1.6.2) (2026-12-28)


### Bug Fixes

* cancelling a check-back also tells the agent ([2f525b5](https://github.com/coolguy1333/deskhand/commit/2f525b555e0b01c89ad26e8a73315387be65fd6b))
* cancelling a check-back also tells the agent ([a9bf728](https://github.com/coolguy1333/deskhand/commit/a9bf7280fc3708dfc3b38924cf310d7410fc0b25))

## [1.6.1](https://github.com/coolguy1333/deskhand/compare/v1.6.0...v1.6.1) (2026-12-28)


### Bug Fixes

* clicks in slow games, messages cut in two, and alarm wording ([e284111](https://github.com/coolguy1333/deskhand/commit/e284111072f5a40523f660c19d032c029f3bbc03))
* hold clicks and keys long enough for slow games ([9cc508f](https://github.com/coolguy1333/deskhand/commit/9cc508f8ab0c57d019b28e7492ad542dafcd292b))
* name the right day for an alarm and cancel it by its time ([acf113a](https://github.com/coolguy1333/deskhand/commit/acf113ab1a87db2c826a20d9e44980a1af6991f1))
* send the whole message when Enter comes during dictation ([cd49a8a](https://github.com/coolguy1333/deskhand/commit/cd49a8aaed58a7e3dd3ae4da94e2c3d783f661e2))
* stop repeating the user's words to an agent ([98bc2da](https://github.com/coolguy1333/deskhand/commit/98bc2da0bee4bee18c9e2f13b95e8e5db4e9589b))

## [1.6.0](https://github.com/coolguy1333/deskhand/compare/v1.5.0...v1.6.0) (2026-12-28)


### Features

* put any window or browser tab in OBS by voice ([139fc9d](https://github.com/coolguy1333/deskhand/commit/139fc9deb18633720e90a93bd1a56abfaac422ba))
* put any window or browser tab in OBS by voice ([c42bcbf](https://github.com/coolguy1333/deskhand/commit/c42bcbfec53fc7d0c686799f4a25d97a369da702))


### Bug Fixes

* copy from the agent view through Klipper first ([2ab98e6](https://github.com/coolguy1333/deskhand/commit/2ab98e68a1ab65f4861acb76126d4eca9b004033))
* let a brand-new agent come back later ([b92b58f](https://github.com/coolguy1333/deskhand/commit/b92b58fde80f15e2a918927f72da22993a421103))

## [1.5.0](https://github.com/coolguy1333/deskhand/compare/v1.4.0...v1.5.0) (2026-12-28)


### Features

* agents use your screen without taking your mouse or keyboard ([94346cc](https://github.com/coolguy1333/deskhand/commit/94346cc6056d105d19af459005f9660781698323))
* agents use your screen without taking your mouse or keyboard ([d55b0d0](https://github.com/coolguy1333/deskhand/commit/d55b0d07ea5cc374d51f3740b49ba5f19ac320a1))

## [1.4.0](https://github.com/coolguy1333/deskhand/compare/v1.3.3...v1.4.0) (2026-12-26)


### Features

* sonnet and opus use the newest model, checked daily ([07fd529](https://github.com/coolguy1333/deskhand/commit/07fd5292fb044c88e03ccd137fb043e953a7131a))
* sonnet and opus use the newest model, checked daily ([a0549bc](https://github.com/coolguy1333/deskhand/commit/a0549bc84892626ce4221a73ff4f0aa41a79d599))

## [1.3.3](https://github.com/coolguy1333/deskhand/compare/v1.3.2...v1.3.3) (2026-12-26)


### Bug Fixes

* **desk:** hand pages back only while the screen is locked or blanked ([7b8be4a](https://github.com/coolguy1333/deskhand/commit/7b8be4af1106d2498c36dbdd087416e85e039169))
* **desk:** hand pages back only while the screen is locked or blanked ([10d6c27](https://github.com/coolguy1333/deskhand/commit/10d6c270f701b376338ab7e1608416eceedbe0db))

## [1.3.2](https://github.com/coolguy1333/deskhand/compare/v1.3.1...v1.3.2) (2026-12-26)


### Bug Fixes

* **brain:** pick Sonnet for research and keep effort at medium ([9712df7](https://github.com/coolguy1333/deskhand/commit/9712df74c81749674484d5dff6b95fe6d44ba0d0))
* pick Sonnet for research jobs and keep effort at medium ([e448f91](https://github.com/coolguy1333/deskhand/commit/e448f911c152ffd8dc0ee47b9a086a4b7d609470))

## [1.3.1](https://github.com/coolguy1333/deskhand/compare/v1.3.0...v1.3.1) (2026-12-26)


### Bug Fixes

* **obs:** record with a friend's Discord stream reliably ([c6c77ce](https://github.com/coolguy1333/deskhand/commit/c6c77ce308ca6995fed88f9f5044daf2bb5d9fae))
* **view:** stop pictures flickering while scrolling the Watch window ([260c942](https://github.com/coolguy1333/deskhand/commit/260c942925b510d4f2e9a621de0693a30fb71377))
* Watch window picture flicker and recording with a Discord stream ([bc8eb8e](https://github.com/coolguy1333/deskhand/commit/bc8eb8e1445da37e090d7dd9660ff5175ee2a2c3))

## [1.3.0](https://github.com/coolguy1333/deskhand/compare/v1.2.0...v1.3.0) (2026-12-23)


### Features

* fast screen tasks, game desks, OBS streaming and jobs that come back later ([df49580](https://github.com/coolguy1333/deskhand/commit/df49580a83fc285125f6ff3917838a971cf1c16e))
* fast screen tasks, game desks, OBS streaming and jobs that come back later ([05b85df](https://github.com/coolguy1333/deskhand/commit/05b85df6a5911adc9b6d0fbb116f5f70bd1cb8ff))

## [1.2.0](https://github.com/coolguy1333/deskhand/compare/v1.1.0...v1.2.0) (2026-12-22)


### Features

* speak an agent's progress updates the moment it writes them ([a05bedf](https://github.com/coolguy1333/deskhand/commit/a05bedf4f6f57580cc19974cb64fa85477597366))
* speak an agent's progress updates the moment it writes them ([1d70324](https://github.com/coolguy1333/deskhand/commit/1d70324cb13456c87584847e965d4983ae1068a4))

## [1.1.0](https://github.com/coolguy1333/deskhand/compare/v1.0.0...v1.1.0) (2026-12-22)


### Features

* agents can ask questions that are not just yes or no ([3618ebe](https://github.com/coolguy1333/deskhand/commit/3618ebee6e2cb11f7015e6ed008fef9de14eff7b))
* agents can ask questions that are not just yes or no ([d40134e](https://github.com/coolguy1333/deskhand/commit/d40134e1383ac3ba0541c88c8cb4c57bffe70a40))
* much faster screen and desk control, with a change report ([d996677](https://github.com/coolguy1333/deskhand/commit/d99667756c593ec93108d6f1d3f4e93a9a86836f))
* much faster screen and desk control, with a change report ([a5f642e](https://github.com/coolguy1333/deskhand/commit/a5f642e6d683065214727e9f6cbe72149c286bec))

## 1.0.0 (2026-12-22)


### Features

* rename the project to Deskhand ([00bd96d](https://github.com/coolguy1333/deskhand/commit/00bd96d53ffb7ca088a9ae0ab8d6fce7ba55532e))
* rename the project to Deskhand ([9f66363](https://github.com/coolguy1333/deskhand/commit/9f66363a3a5268dbb9250a2d4c0a8c000bb06a3e))
* voice assistant for the KDE desktop with Claude Code agents ([9bec5bb](https://github.com/coolguy1333/deskhand/commit/9bec5bbb39d4c2d39302f73439ec594a27ed2d27))
* voice assistant with Claude Code agents, Linux packaging and CI ([b8cc85c](https://github.com/coolguy1333/deskhand/commit/b8cc85cb87ad42b2bfaa3b25618da228ac9b51fc))


### Bug Fixes

* work on any KDE desktop, not only the original setup ([5f19892](https://github.com/coolguy1333/deskhand/commit/5f19892a3d6b85c0aa5a4e78518bd48c27e9c6f8))
* work on any KDE desktop, not only the original setup ([8770996](https://github.com/coolguy1333/deskhand/commit/87709962e7055538438cdc6570baf7a56498aebe))
