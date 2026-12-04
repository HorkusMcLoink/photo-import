# Putting Photo Import on GitHub (first time)

You only do steps 1-3 once.

1. **Create a GitHub account** at https://github.com/signup (free).
2. **Check that git is installed.** Open Terminal and run `git --version`.
   If macOS offers to install the developer tools, accept (this is the same Command Line Tools install that
   lets Photo Import build its window and image-analysis helper). Then tell git who you are:
   ```
   git config --global user.name "Your Name"
   git config --global user.email "you@example.com"
   ```
   (Use the email on your GitHub account, or the private `...@users.noreply.github.com` address from
   GitHub > Settings > Emails.)
3. **Create the empty repository.** On github.com click **+ > New repository**. Name it `photo-import`,
   choose Public (so friends can see it) or Private, and leave "Add a README", ".gitignore" and "license"
   all **unchecked**. Click **Create repository**.
4. **Unzip `photo-import-repo.zip`** (for example on your Desktop) and edit two things:
   - `LICENSE`: replace `<your name>` with your name.
   - `README.md`: replace `<you>` in the clone URL with your GitHub username.
5. **Push it.** In Terminal (replace `<you>`):
   ```
   cd ~/Desktop/photo-import
   git init -b main
   git add .
   git commit -m "Photo Import 1.7"
   git remote add origin https://github.com/<you>/photo-import.git
   git push -u origin main
   ```
   GitHub no longer accepts your account password here. When Terminal asks for a password, paste a
   **personal access token**: github.com > Settings > Developer settings > Personal access tokens >
   Tokens (classic) > Generate new token, tick the `repo` box, copy the token (it is shown once).
   (Alternative: install GitHub's command-line tool with `brew install gh`, run `gh auth login`, and
   skip the token.)
6. **Reload your repo page** on github.com; the code and README should be there.
7. **Share the app with friends (optional).** On the repo page click **Releases > Create a new release**,
   tag `v1.7`, drag in `PhotoImport.zip` (the built app), and publish. Friends download it from there and
   use System Settings > Privacy & Security > **Open Anyway** on first launch, or they can run `./build.sh`.

## Later: publishing a new version
```
cd ~/Desktop/photo-import
# replace the files in src/ with the new ones, then:
git add .
git commit -m "Describe what changed"
git push
```
