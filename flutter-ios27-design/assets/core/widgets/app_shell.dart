import 'package:flutter/cupertino.dart';
import 'package:liquid_glass_widgets/liquid_glass_widgets.dart';
import '../theme/app_colors.dart';
import '../theme/app_text.dart';
import 'app_background.dart';
import 'app_layout.dart';
import 'scroll_edge_bar.dart';

/// One tab of an [AppShell].
class ShellTab {
  final String title;
  final IconData icon;

  /// A different glyph while selected. Rarely needed: iOS draws tab icons
  /// filled in both states (pass `house_fill` as [icon]) and tells the
  /// selected one by its tint alone.
  final IconData? activeIcon;

  /// Builds the tab's page; hand the controller to a [TabPage].
  final Widget Function(GlassLargeTitleController largeTitle) builder;

  /// Glass buttons in the navigation bar while this tab is selected.
  final List<Widget> Function(BuildContext context)? actions;

  /// Strength of the background wash: 1 on a hero tab, less on lists.
  final double wash;

  const ShellTab({
    required this.title,
    required this.icon,
    this.activeIcon,
    required this.builder,
    this.actions,
    this.wash = 0.55,
  });
}

/// Tab root: one glass navigation bar and tab bar shared by all tabs, each
/// tab keeping its own scroll position and large title.
class AppShell extends StatefulWidget {
  final List<ShellTab> tabs;

  /// Color of the background wash. Pass a state color (green while something
  /// runs, blue once done) and the backdrop follows the app's state.
  final Color tint;

  const AppShell({super.key, required this.tabs, this.tint = AppColors.accent});

  @override
  State<AppShell> createState() => _AppShellState();
}

class _AppShellState extends State<AppShell> {
  int _selected = 0;
  late final List<GlassLargeTitleController> _largeTitles = List.generate(
    widget.tabs.length,
    (_) => GlassLargeTitleController(),
  );

  @override
  void dispose() {
    for (final controller in _largeTitles) {
      controller.dispose();
    }
    super.dispose();
  }

  /// Tapping the selected tab again scrolls it to the top, as on iOS. As of
  /// liquid_glass_widgets 1.16, GlassTabBar reports the selected tab only
  /// when VoiceOver activates it, not on a finger tap.
  void _onTabSelected(int index) {
    if (index != _selected) {
      setState(() => _selected = index);
      return;
    }
    final scroll = _largeTitles[index].scrollController;
    if (scroll.hasClients) {
      scroll.animateTo(
        0,
        duration: const Duration(milliseconds: 500),
        curve: Curves.easeOutCubic,
      );
    }
  }

  static bool _isDark(BuildContext context) =>
      CupertinoTheme.brightnessOf(context) == Brightness.dark;

  /// The selected tab's color: the accent, a step lighter in dark mode,
  /// where the pill behind it is nearly black.
  static Color _tabTint(BuildContext context) {
    final accent = CupertinoDynamicColor.resolve(AppColors.accent, context);
    return _isDark(context) ? Color.lerp(accent, CupertinoColors.white, 0.3)! : accent;
  }

  /// The tab bar's glass is denser than a button's: on iOS 27 what scrolls
  /// under it is a faint shadow, not a readable smear (measured on 27.0: a
  /// bar of #F8F8F8 in light and #434446 in dark, black text behind it
  /// shifting the color by about 4 %).
  static LiquidGlassSettings _tabBarGlass(BuildContext context) => _isDark(context)
      ? LiquidGlassSettings.ios27Dark.copyWith(glassColor: const Color(0xE0434446))
      : LiquidGlassSettings.ios27Light.copyWith(glassColor: const Color(0xEBF8F8F8));

  @override
  Widget build(BuildContext context) {
    final tab = widget.tabs[_selected];
    final largeTitle = _largeTitles[_selected];

    // The status-bar tap scrolls the PrimaryScrollController found above the
    // scaffold (GlassScaffold builds a CupertinoPageScaffold), so the current
    // tab's controller goes here. Inside the body it is switched off again,
    // or every scroll view without its own controller would attach to it.
    return PrimaryScrollController(
      controller: largeTitle.scrollController,
      child: _scaffold(context, tab, largeTitle),
    );
  }

  Widget _scaffold(
    BuildContext context,
    ShellTab tab,
    GlassLargeTitleController largeTitle,
  ) {
    return GlassScaffold(
      background: AppBackground(tint: widget.tint, intensity: tab.wash),
      statusBarStyle: GlassStatusBarStyle.auto,
      // iOS 27 edges: a frosted strip on top, nothing above the tab bar.
      edgeFade: false,
      bodyOverlays: [
        Positioned(
          top: 0,
          left: 0,
          right: 0,
          child: ListenableBuilder(
            listenable: largeTitle,
            builder: (context, _) => ScrollEdgeBar(
              progress: largeTitle.collapseProgress,
              height: AppLayout.scrollEdgeHeight(context),
            ),
          ),
        ),
      ],
      appBar: GlassAppBar(
        title: Text(tab.title),
        largeTitleController: largeTitle,
        actions: tab.actions?.call(context),
      ),
      bottomBar: GlassTabBar.bottom(
        // As native: a capsule no wider than its tabs, 62 pt tall, 10 pt
        // semibold labels (the style replaces the package's, size included),
        // the selected tab in the accent on a darker pill.
        horizontalPadding: AppLayout.tabBarPadding(context, tabs: widget.tabs.length),
        barHeight: AppLayout.tabBarHeight,
        textStyle: AppText.tabLabel,
        // With Increase Contrast the package draws the bar solid by itself;
        // settings of our own would switch that off.
        settings: MediaQuery.highContrastOf(context) ? null : _tabBarGlass(context),
        indicatorColor: _isDark(context) ? const Color(0x73000000) : const Color(0x14000000),
        selectedIconColor: _tabTint(context),
        selectedLabelColor: _tabTint(context),
        tabs: [
          for (final t in widget.tabs)
            GlassTab(
              icon: Icon(t.icon),
              activeIcon: t.activeIcon == null ? null : Icon(t.activeIcon),
              label: t.title,
            ),
        ],
        selectedIndex: _selected,
        onTabSelected: _onTabSelected,
      ),
      body: PrimaryScrollController.none(
        child: IndexedStack(
          index: _selected,
          children: [
            for (var i = 0; i < widget.tabs.length; i++)
              widget.tabs[i].builder(_largeTitles[i]),
          ],
        ),
      ),
    );
  }
}

/// A tab's page under the shared glass bars: room for the navigation bar,
/// the large title, then the content inside the gutter, ending clear of the
/// floating tab bar.
class TabPage extends StatelessWidget {
  final String title;
  final GlassLargeTitleController largeTitle;

  /// Optional line under the large title, e.g. today's date.
  final String? subtitle;

  /// The content as box widgets…
  final List<Widget> children;

  /// …or as one sliver, for long lazily built lists.
  final Widget? sliver;

  const TabPage({
    super.key,
    required this.title,
    required this.largeTitle,
    this.subtitle,
    this.children = const [],
    this.sliver,
  });

  @override
  Widget build(BuildContext context) {
    final gutter = AppLayout.gutter(context);
    final subtitle = this.subtitle;

    return CustomScrollView(
      controller: largeTitle.scrollController,
      slivers: [
        SliverToBoxAdapter(
          child: SizedBox(height: AppLayout.topInset(context)),
        ),
        GlassLargeTitle(
          text: title,
          controller: largeTitle,
          padding: EdgeInsetsDirectional.fromSTEB(
            gutter + 4,
            0,
            gutter,
            subtitle == null ? 8 : 0,
          ),
        ),
        if (subtitle != null)
          SliverToBoxAdapter(
            child: Padding(
              padding: EdgeInsetsDirectional.fromSTEB(gutter + 4, 0, gutter, 0),
              child: Text(
                subtitle,
                style: AppText.subheadline.copyWith(
                  color: CupertinoColors.secondaryLabel.resolveFrom(context),
                ),
              ),
            ),
          ),
        SliverPadding(
          padding: EdgeInsets.fromLTRB(
            gutter,
            subtitle == null ? 8 : 24,
            gutter,
            AppLayout.bottomInset(context),
          ),
          sliver: sliver ?? SliverList.list(children: children),
        ),
      ],
    );
  }
}
