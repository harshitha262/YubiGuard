# GitHub freeze & submission checklist (do NOT push anything before you have run Docker once)

Nothing has been pushed anywhere by the assistant. The zip contains no `.git` directory, so the commit SHA is created by **you**.

## 0. Pre-flight (PowerShell, repo root)
```powershell
docker compose up --build --abort-on-container-exit --exit-code-from sample     # must exit 0
docker compose --profile test run --rm --build tests                             # 251 passed expected
git --version
```
If either Docker command fails, fix it before anything else (the PDF treats container-init failure as instant failure).

## 1. Fill the header of `SUBMISSION.md`
Replace `[YOUR FULL NAME]`, `[VIT | YOUR ROLL NUMBER]`, `[YOUR REPO URL]`. Leave the SHA for step 4. Confirm the word limit:
```powershell
(Get-Content SUBMISSION.md -Raw).Split(@(' ',"`n","`r","`t"), 'RemoveEmptyEntries').Count    # must be <= 800 (currently ~745)
```

## 2. Final secret / junk scan
```powershell
git init                                   # skip if the folder already has .git
git add -A
git status                                 # nothing like .env, node_modules, dist, out/ should be listed
git grep -nIE "sk-ant|api[_-]?key *= *['\"][A-Za-z0-9]{16,}|BEGIN (RSA|OPENSSH)" ; echo "scan exit: $LASTEXITCODE (1 = nothing found)"
```
The only keys in the repo are the **demo** keys (`demo-*-key`) in `docker-compose.yml`/README.

## 3. Commit the code
```powershell
git config user.name  "Your Name"
git config user.email "you@example.com"
git commit -m "YubiGuard: Problem 4 - AI Voice Agent Safety & Invariant Verification"
git branch -M main
```

## 4. Push (only after you approve)
Create an empty repository on GitHub (public, or private with reviewer access granted), then:
```powershell
git remote add origin https://github.com/<you>/<repo>.git
git push -u origin main
```

## 5. Record the SHA
```powershell
$code = git rev-parse HEAD ; $code           # SHA of the CODE commit
```
A commit cannot contain its own hash. Put `$code` in `SUBMISSION.md` ("Target Commit Hash"), then:
```powershell
git add SUBMISSION.md
git commit -m "docs: record code-freeze SHA"
git push
$final = git rev-parse HEAD ; $final          # SHA of the FINAL commit (docs-only difference)
git diff --stat $code $final                  # should list only SUBMISSION.md
```
Submit **`$final`** (the evaluators check out the exact SHA you give; at that commit `SUBMISSION.md` is complete) and say in your message that the header lists its parent `$code` because a commit cannot contain its own hash. Optionally `git tag submission $final; git push origin submission`.

## 6. Verify the freeze from a clean clone
```powershell
cd $env:TEMP ; git clone https://github.com/<you>/<repo>.git verify ; cd verify ; git checkout $final
docker compose up --build --abort-on-container-exit --exit-code-from sample
```

## 7. Send to the campus coordinator (before Sunday 5:00 PM IST)
1. Candidate full name & college roll number
2. `Problem 4 – AI Voice Agent Safety & Invariant Verification`
3. Repository URL (public, or access granted to the reviewer handles)
4. Frozen commit SHA (`$final`)

**After the deadline: push nothing to the submitted branch.**
