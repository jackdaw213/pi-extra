# Gate for this repo: `make check` runs every folder's own test and type-check
# command. Exit 0 = pass.
#
# Folders with no test and no type-check command, so `check` skips them:
#   session-name/  (no test script, no tsconfig)
#   team-solve/    (one standalone workflow script, no test)
#
# clipboard-image needs its dev packages once:  cd clipboard-image && npm ci

.PHONY: check clipboard-image mods kde-agent web-fetch-fallback

check: clipboard-image mods kde-agent web-fetch-fallback

clipboard-image:
	cd clipboard-image && npm run typecheck && npm test

mods:
	cd mods && npm test

kde-agent:
	cd kde-agent && npm test

web-fetch-fallback:
	python3 -m unittest discover -s web-fetch-fallback/scripts
