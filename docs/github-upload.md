# ResearchOS 上传 GitHub 指南

代码上传到 [JackeyChen-Yu/ResearchOS](https://github.com/JackeyChen-Yu/ResearchOS) 的 `main` 分支。以后只更新代码时，执行「日常上传」即可。需要给用户提供安装包时，再执行「发布 macOS 安装包」。

## 首次准备

### 1. 登录 GitHub

在 macOS「终端」检查 Git 和 GitHub CLI。

```bash
git --version
gh --version
```

如果缺少 Git，运行 `xcode-select --install`。如果缺少 `gh`，运行 `brew install gh`。遇到 Homebrew 的下载文件占用提示时，先等待之前的安装命令结束，或在原终端按 `Ctrl+C` 停止那次安装，然后重新执行。

```bash
gh auth status
```

如果还没登录，用浏览器完成授权。确认登录的是对 ResearchOS 有写权限的 GitHub 账号。

```bash
gh auth login --hostname github.com --git-protocol https --web
```

让 Git 使用已授权的 GitHub CLI 凭证。[GitHub CLI 登录说明](https://cli.github.com/manual/gh_auth_login) · [Git 凭证配置说明](https://cli.github.com/manual/gh_auth_setup-git)

```bash
gh auth setup-git --hostname github.com
```

### 2. 准备有 Git 历史的工作目录

当前桌面的 `ResearchOS` 目录没有 Git 元数据。以后如果换了目录，可用下面的命令确认。

```bash
cd ~/Desktop/ResearchOS
git status
git remote -v
```

如果能看到 Git 状态，且 `origin` 指向 `JackeyChen-Yu/ResearchOS`，继续使用这个目录。如果出现 `not a git repository`，把现有目录保留在原处，在旁边克隆一份带提交历史的工作目录。后续编辑和上传都在 `ResearchOS-git` 中进行。需要上传旧目录里独有的改动时，先逐个比较和复制相关源文件。[GitHub 克隆仓库说明](https://docs.github.com/en/repositories/creating-and-managing-repositories/cloning-a-repository)

```bash
git clone https://github.com/JackeyChen-Yu/ResearchOS.git ~/Desktop/ResearchOS-git
cd ~/Desktop/ResearchOS-git
git remote -v
```

如果 Git 在首次提交时提示 `Author identity unknown`，在该仓库配置提交者名称和邮箱。公开仓库可以使用 GitHub「Settings → Emails」显示的完整 `noreply` 邮箱。

```bash
git config user.name "你的 GitHub 用户名"
git config user.email "从 GitHub 复制的 noreply 邮箱"
```

## 日常上传

1. 在有 Git 历史的 ResearchOS 目录里，修改代码前先同步远端。

   ```bash
   git status
   git switch main
   git pull --ff-only origin main
   ```

2. 改完代码后，查看改动和暂存内容。

   ```bash
   git status --short
   git diff
   git add -A
   git diff --cached --stat
   git diff --cached
   ```

   核对新增文件和暂存差异。测试代码、合成测试语料和 `.env.example` 可以随源码提交。实际的 `.env`、`.connection.json`、研究记录、虚拟环境和 `dist/` 构建产物应留在本机，项目的 `.gitignore` 已包含这些路径。如果暂存了无关文件，用 `git restore --staged -- 文件路径` 撤出暂存区。

3. 用一句话写明改动内容，提交后推送到 GitHub。

   ```bash
   git commit -m "修复论文检索的日期筛选"
   git push origin main
   git log -1 --oneline
   ```

4. 在 [GitHub 提交记录](https://github.com/JackeyChen-Yu/ResearchOS/commits/main/) 核对最新提交，再到 [Actions](https://github.com/JackeyChen-Yu/ResearchOS/actions) 查看这次推送触发的测试。

### 常见问题

| 终端提示 | 处理方法 |
| --- | --- |
| `not a git repository` | 切换到克隆后的工作目录，再运行 `git status`。 |
| `Permission denied` 或认证失败 | 检查 `git remote -v` 和 `gh auth status`，确认远端地址和登录账号。HTTPS 远端可重新运行 `gh auth setup-git --hostname github.com`。 |
| `non-fast-forward` 或 `fetch first` | 远端已有新提交。工作区干净且本地改动已提交时，运行 `git pull --rebase origin main`。出现冲突后，修好冲突文件、执行 `git add 文件路径` 和 `git rebase --continue`，再推送。想先退出这次合并过程，可用 `git rebase --abort`。 |

如果 `github.com` 连接持续超时，先确认网络能访问仓库。已配置 GitHub SSH 密钥时，也可以按照 GitHub 的说明检查 SSH 443 端口是否可用。[GitHub 的 SSH 443 说明](https://docs.github.com/en/authentication/troubleshooting-ssh/using-ssh-over-the-https-port)

## 发布 macOS 安装包

需要 Apple Silicon Mac、Xcode 命令行工具、Python 3.12、uv 和 `.nvmrc` 指定的 Node.js 版本。以下命令在项目根目录、同一个终端中运行。[桌面版构建说明](macos.md)

1. 如果发布新版本，先同步 `pyproject.toml`、`web/package.json` 和 `web/package-lock.json` 里的项目版本，再运行 `uv lock` 更新 Python 锁文件。按上面的流程将版本改动提交到 `main`，等待 Actions 通过。给已上传的源码版本补发 DMG 时，可以直接用它当前的版本号。

2. 先运行 `git fetch origin`，确认 `git status --short` 无输出，且 `git rev-parse HEAD origin/main` 打印的两个提交号一致。构建、运行安装包中的服务，并核对 DMG 校验和。

   ```bash
   release_version=$(uv run --frozen python -c 'import tomllib; print(tomllib.load(open("pyproject.toml", "rb"))["project"]["version"])')
   output="dist/macos-$release_version"
   dmg="ResearchOS-$release_version-macOS-arm64.dmg"

   bash scripts/build_macos.sh "$output" &&
     uv run python scripts/verify_macos.py "$output/ResearchOS.app" &&
     (cd "$output" && shasum -a 256 -c "$dmg.sha256")
   ```

   如果输出目录已有 `ResearchOS.app`，将 `output` 改成一个新的目录后重新构建。保持后面发布命令使用同一个 `output`。

3. 验证通过后，为当前提交创建并推送版本标签。然后用该标签创建预览版 Release，上传 DMG 和校验文件。[GitHub CLI 发布说明](https://cli.github.com/manual/gh_release_create)

   ```bash
   tag="v$release_version"
   git tag -a "$tag" -m "ResearchOS $release_version" &&
     git push origin "$tag" &&
     gh release create "$tag" "$output/$dmg" "$output/$dmg.sha256" \
       --repo JackeyChen-Yu/ResearchOS --verify-tag --prerelease \
       --title "ResearchOS $release_version" --generate-notes
   ```

   如果这个标签已经推送过，先用 `git show "$tag"` 确认它指向你构建时的提交，再单独运行 `gh release create` 命令。打开 [Releases](https://github.com/JackeyChen-Yu/ResearchOS/releases) 确认版本号及两个下载附件。
