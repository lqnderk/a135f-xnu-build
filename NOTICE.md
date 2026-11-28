# A135F XNU build

This repository contains the GitHub Actions recipe and source patches for building an experimental SM-A135F kernel. The workflow runs manually on GitHub's standard public `macos-15` runner.

## Source and licensing

The XNU patches modify Apple XNU 8796.141.3 and are distributed under the Apple Public Source License 2.0. The license text is in [LICENSE-APSL-2.0.txt](LICENSE-APSL-2.0.txt). The upstream source and copyright notices are in the [Apple XNU release](https://github.com/apple-oss-distributions/xnu/tree/xnu-8796.141.3).

- `0153-xcode16-iig-iorpc-kernelcontent.patch` is the original Xcode 16 IORPC compatibility patch from [ios-switch](https://github.com/urielc918/ios-switch/blob/800e5d009e657ad88c3f43a29b223bf541f219e7/xnu/patches/0153-xcode16-iig-iorpc-kernelcontent.patch), dated 5 November 2026. The upstream Git blob is `25d46db85be9bfba485ec6f84b69cae0dfa3c744`.
- `9000-a135f-native.patch` adds the A135F board configuration, boot CPU, Exynos GICv2 and timer routing, and Samsung UART diagnostics. The A135F changes were made on 28 November 2026. The patch builds on [ios-sweet](https://github.com/dipa-studio/ios-sweet/tree/fdad0de8dc0e75c5ea84762adc03f7232dc91f19) and adapts the GICv2 implementation from [ios-galaxy-s8](https://github.com/Floppikrob/ios-galaxy-s8/blob/04b41729e89f702261e5599dbe3677e8ee5f5ee3/xnu/patches/0086-a5xelte-gicv2-platform.patch), whose [README](https://github.com/Floppikrob/ios-galaxy-s8/blob/04b41729e89f702261e5599dbe3677e8ee5f5ee3/README.md#license) identifies its XNU patches as APSL 2.0.

The workflow fetches the pinned public source checkouts at build time. The build log, the verified kernel if built, and its SHA-256 manifest are retained as public workflow artifacts for seven days.
