#include "CMainWindow.h"

#include "PluginManager.h"
#include "CommonFunc.h"
#include "ListWidget.h"
#include "FramePluginInterface.h"

#include <QPushButton>
#include <QStackedLayout>
#include <QPluginLoader>
#include <QDebug>
#include <QVBoxLayout>
#include <QWidget>
#include <QShortcut>
#include <QEvent>
#include <DFontSizeManager>
#include <QStackedWidget>
#include <QResizeEvent>
#include "PageIndicator.h"
#include <QMouseEvent>
#include <QFileInfo>
#include <QPainter>
#include <QScreen>
#include <QTimer>
#include <QWindow>

MainWindow::MainWindow(QWidget *parent):QMainWindow (parent),
    m_framePartition(nullptr),
    m_framePrepare(nullptr),
    m_frameApplication(nullptr)
{
    setWindowFlag(Qt::FramelessWindowHint);
    initUI();

    // 开启安装器系统调试窗口
    if (CommonFunc::getSettingsBool("DI_USE_DEBUG_FRAME")) {
        auto *shortcut = new QShortcut(QKeySequence("Ctrl+L"), this);
        connect(shortcut, &QShortcut::activated, this, &MainWindow::debugShell);
    }
}

void MainWindow::initUI()
{
    QWidget *centerWidget = new QWidget;
    QVBoxLayout *main_layout = new QVBoxLayout(centerWidget);
    main_layout->setContentsMargins(0, 0, 0, 0);
    main_layout->setSpacing(0);
    //head
    m_headerLayout = new QHBoxLayout;
    auto *headLayout = m_headerLayout;
    headLayout->setContentsMargins(60, 0, 60, 0);
    QWidget *logoWidget = new QWidget;
    QVBoxLayout *logoLayout = new QVBoxLayout;
    logoLayout->setContentsMargins(0, 40, 0, 0);
    logoLayout->setSpacing(0);
    logoWidget->setLayout(logoLayout);
    QLabel *logoLabel = new QLabel;
    QPixmap logo(CommonFunc::getSystemLogo());
    logoLabel->setPixmap(logo.scaledToHeight(24, Qt::SmoothTransformation));
    logoLayout->addWidget(logoLabel, 0, Qt::AlignTop | Qt::AlignLeft);

    QWidget *titleWidget = new QWidget;
    QVBoxLayout *titleLayout = new QVBoxLayout;
    if (CommonFunc::isBigScreen()) {
        titleLayout->setContentsMargins(0, 0, 0, 40);
    } else {
        titleLayout->setContentsMargins(0, 0, 0, 10);
    }
    
    titleLayout->setSpacing(0);
    titleWidget->setLayout(titleLayout);
    m_titleLabel = new QLabel;
    if (CommonFunc::isBigScreen()) {
        m_titleLabel->setContentsMargins(0, 40, 0, 0);
    } else {
        m_titleLabel->setContentsMargins(0, 10, 0, 0);
    }
    

    DFontSizeManager::instance()->bind(m_titleLabel, DFontSizeManager::T2);
    m_titleLabel->setStyleSheet("color:white");
    titleLayout->addWidget(m_titleLabel, 0, Qt::AlignBottom | Qt::AlignHCenter);

    headLayout->addWidget(logoWidget);
    headLayout->addWidget(titleWidget);
    headLayout->addWidget(new QWidget);
    //mid
    QHBoxLayout *midLayout = new QHBoxLayout;
    midLayout->setContentsMargins(0, 0, 0, 0);
    m_pluginWidget = new QStackedWidget;
    m_pluginWidget->setFixedSize(CommonFunc::getShowSize());

    midLayout->addWidget(m_pluginWidget, 0, Qt::AlignCenter);
    //bottom
    QHBoxLayout *bottomLayout = new QHBoxLayout;
    m_pageWidgets = new PageIndicator;
    m_pageWidgets->setFixedWidth(CommonFunc::getShowSize().width());
    bottomLayout->addWidget(m_pageWidgets, 0, Qt::AlignCenter);
    connect(m_pluginWidget, &QStackedWidget::currentChanged, m_pageWidgets, &PageIndicator::setCurrentPage);
    connect(m_pluginWidget, &QStackedWidget::currentChanged, this, &MainWindow::setPluginSize);
    //
    main_layout->addLayout(headLayout);
    main_layout->addLayout(midLayout);
    main_layout->addLayout(bottomLayout);
    setCentralWidget(centerWidget);
    updateTs();
}

void MainWindow::setPluginSize()
{
    QSize pageSize = CommonFunc::getShowSize();
    if (m_framePartition && m_pluginWidget->currentWidget() == m_framePartition) {
        if (const QScreen *output = screen()) {
            const QSize displaySize = output->size();
            const int headerAndFooter = m_headerLayout->sizeHint().height() + m_pageWidgets->height();
            pageSize.setWidth(qBound(1, displaySize.width() - 48, 1200));
            pageSize.setHeight(qBound(1, displaySize.height() - headerAndFooter - 24, 840));
        }
    }
    if (m_pluginWidget->maximumSize() != pageSize) {
        m_pluginWidget->setFixedSize(pageSize);
        m_pageWidgets->setFixedWidth(pageSize.width());
    }
}

void MainWindow::showInstallerFullScreen()
{
    // Start at the output size and request fullscreen after the native
    // window becomes visible to the XWayland window manager.
    if (const QScreen *output = screen())
        setGeometry(output->geometry());
    m_fullScreenOnExpose = true;
    show();
}

bool MainWindow::eventFilter(QObject *watched, QEvent *event)
{
    // QCoreApplication::quit() is cancellable in Qt 6 and normally arrives as
    // QEvent::Quit. Refuse it outright while the installation owns the target,
    // even if the quit request did not come from the in-page close button.
    if (event->type() == QEvent::Quit
            && !CommonFunc::installWorkflow().canExit()) {
        qInfo() << "Ignoring quit request while the installation is active";
        return true;
    }

    if (m_fullScreenOnExpose && event->type() == QEvent::Expose) {
        QWindow *surface = windowHandle();
        if (surface && watched == surface && surface->isExposed()) {
            m_fullScreenOnExpose = false;
            QTimer::singleShot(0, this, &QWidget::showFullScreen);
        }
    }

    if(event->type() == QEvent::MouseButtonPress) {
        QMouseEvent *mouseEv = dynamic_cast<QMouseEvent*>(event);
        if(mouseEv && mouseEv->button() == Qt::RightButton) {
            return true;
        }
    }

    return QMainWindow::eventFilter(watched, event);
}

void MainWindow::showPlugins(const QStack<SPluginInfo> &plugs)
{
    qDebug() << "show Plugins count: " << plugs.size();

    if (!plugs.isEmpty()) {
        nextLists = plugs;

        qDebug() << "page count: " << nextLists.size();
        listWidget->setPageCount(nextLists.size());
        qDebug() << "current page: " << 0;
        listWidget->setCurrentPage(0);
    }

    qDebug() << "show full screen...";
    this->plugins(nextLists);  // 加载主流程插件
}

bool MainWindow::loadPlugins(const QString &pluginType)
{
    if (m_pluginsLoaded)
        return true;
    auto plugins = CommonFunc::getPlugins(pluginType);
    const QStringList required = {
        "libDeepinInstallerLanguage.so", "libDeepinInstallerPartitionFrame.so",
        "libDeepinInstallerPrepareFrame.so", "libDeepinInstallerProgressFrame.so",
        "libDeepinInstallerUserInfoFrame.so", "libDeepinInstallerRegionFormatFrame.so",
        "libDeepinConfigProgressFrame.so"
    };
    auto ordered = plugins;
    for (const QString &filename : required) {
        if (ordered.isEmpty() || QFileInfo(ordered.pop().path).fileName() != filename) {
            qCritical() << "The installation workflow is incomplete or out of order";
            return false;
        }
    }
    if (!ordered.isEmpty())
        return false;
    int totalSize = 0;
    //load plugins
    while (!plugins.isEmpty()) {
        qDebug() << "load plugin:" << plugins.top().path;
        PluginInterface *plu = PluginsManager::instance()->getPlugin(plugins.pop().path);
        FramePluginInterface* frame = dynamic_cast<FramePluginInterface*>(plu);
        if (!frame || !frame->load()) {
            qCritical() << "A required installation page could not be loaded";
            return false;
        }
        {
            totalSize++;
            if(frame->frameName() == gFramePartition) {
                m_framePartition = frame;
            } else if(frame->frameName() == gFramePrepare) {
                m_framePrepare = frame;
            } else if(frame->frameName() == gFrameApplication) {
                m_frameApplication = frame;
            }

            m_pluginWidget->addWidget(frame);
            if(m_pluginWidget->count() == 1) {
                frame->hideBackButton();
            }

            initPluginConnection(frame, m_pluginWidget);
        }
    }

    m_pageWidgets->setPageCount(totalSize);
    m_pageWidgets->setCurrentPage(0);
    m_pluginsLoaded = true;
    return true;
}

void MainWindow::changeEvent(QEvent *event)
{
    if (event->type() == QEvent::LanguageChange) {
        this->updateTs();
    }

    return QWidget::changeEvent(event);
}

void MainWindow::resizeEvent(QResizeEvent *event)
{
    QMainWindow::resizeEvent(event);
    if (m_framePartition)
        setPluginSize();
}

void MainWindow::initTranslator(const QString &locale)
{
    QString tsFile = QString("%1/fedora-dde-installer-%2.qm").arg(DI_I18N_DIR_ENV).arg(locale);
    qInfo() << "set translator to:" << tsFile;
    m_translator->load(tsFile);
}

void MainWindow::initPluginConnection(FramePluginInterface *frame, QStackedWidget *pluginWidget)
{
    connect(frame, &FramePluginInterface::next, this, [this, frame, pluginWidget] {
        if (pluginWidget->currentWidget() != frame)
            return;
        if (frame->frameName() == gFrameInstall
                && !CommonFunc::installWorkflow().canEditUser())
            return;
        const int nextIndex = pluginWidget->currentIndex() + 1;
        if (nextIndex >= pluginWidget->count())
            return;
        auto *nextFrame = qobject_cast<FramePluginInterface *>(pluginWidget->widget(nextIndex));
        if (!CommonFunc::installWorkflow().canChangePartitions() && nextFrame) {
            nextFrame->hideCloseButton();
            if (nextFrame->frameName() == gFrameUserInfo)
                nextFrame->hideBackButton();
        }
        pluginWidget->setCurrentIndex(nextIndex);
    });

    connect(frame, &FramePluginInterface::back, this, [frame, pluginWidget] {
        if (pluginWidget->currentWidget() != frame)
            return;
        const int previousIndex = pluginWidget->currentIndex() - 1;
        if (previousIndex < 0)
            return;
        if (!CommonFunc::installWorkflow().canChangePartitions()) {
            if (!CommonFunc::installWorkflow().canEditUser())
                return;
            int installIndex = -1;
            for (int i = 0; i < pluginWidget->count(); ++i) {
                auto *candidate = qobject_cast<FramePluginInterface *>(pluginWidget->widget(i));
                if (candidate && candidate->frameName() == gFrameInstall)
                    installIndex = i;
            }
            // Never return to a destructive step after the target is installed.
            if (installIndex < 0 || previousIndex <= installIndex)
                return;
        }
        pluginWidget->setCurrentIndex(previousIndex);
    });

    connect(frame, &FramePluginInterface::onChangeLanguage, this, &MainWindow::initTranslator);
}

void MainWindow::closeEvent(QCloseEvent *event)
{
    event->ignore();
}

void MainWindow::showEvent(QShowEvent *event)
{
    QMainWindow::showEvent(event);
}

void MainWindow::paintEvent(QPaintEvent *event)
{
    QPainter painter(this);
    painter.setRenderHint(QPainter::Antialiasing);
    painter.setRenderHint(QPainter::SmoothPixmapTransform);
    QPixmap bgPixmap(CommonFunc::getMainGifAnimations());
    painter.drawPixmap(0, 0, width(), height(), bgPixmap);

    QMainWindow::paintEvent(event);
}

void MainWindow::plugins(QStack<SPluginInfo> &lists)
{
    if (lists.isEmpty()) {
        return;
    }

    PluginInterface *plu = PluginsManager::instance()->getPlugin(lists.top().path);
    FramePluginInterface* frame = dynamic_cast<FramePluginInterface*>(plu);
    if (frame && frame->load()) {
        // 加载下一个frame插件
        disconnect(frame, &FramePluginInterface::next, nullptr, nullptr);
        connect(frame, &FramePluginInterface::next, listWidget, &ListWidget::nextPage);
        connect(frame, &FramePluginInterface::next, frame, &FramePluginInterface::hide);
        connect(frame, &FramePluginInterface::next, [=]{
            if (!nextLists.isEmpty()) {
                backLists.push(nextLists.pop());
                plugins(nextLists);
            }
        });

        // 加载上一个frame插件
        disconnect(frame, &FramePluginInterface::back, nullptr, nullptr);
        connect(frame, &FramePluginInterface::back, listWidget, &ListWidget::backPage);
        connect(frame, &FramePluginInterface::back, frame, &FramePluginInterface::hide);
        connect(frame, &FramePluginInterface::back, [=]{
            if (!backLists.isEmpty()) {
                plugins(backLists);
                nextLists.push(backLists.pop());
            }
        });

        frame->setParent(this);
        frame->show();
        if(listWidget->currentIndex() == 0) {
            frame->hideBackButton();
        }
    } else {
        nextLists.pop();
        plugins(nextLists);
    }
}

void MainWindow::debugShell()
{
    if (m_debugShellFrame == nullptr) {
        PluginInterface *plu = PluginsManager::instance()->getPathPlugin(QString("%1/libDebugShellFrame.so").arg(CommonFunc::getSystemEnv(DI_INSTALL_MODULE_DIR_ENV)));
        if(plu && plu->load()) {
            m_debugShellFrame = dynamic_cast<FramePluginInterface *>(plu);
            m_debugShellFrame->setParent(this);
            m_debugShellFrame->setWindowTitle(QString(::QObject::tr("Debug Shell")));
            m_debugShellFrame->setWindowFlags(Qt::Dialog | Qt::WindowStaysOnTopHint | Qt::WindowTitleHint | Qt::WindowMaximizeButtonHint | Qt::WindowCloseButtonHint);
            m_debugShellFrame->resize(600, 400);
            m_debugShellFrame->move(0,0);
        }
    }

    if (m_debugShellFrame != nullptr) {
        m_debugShellFrame->activateWindow();
        m_debugShellFrame->isHidden() ? m_debugShellFrame->show() : m_debugShellFrame->hide();
    }
}

void MainWindow::updateTs()
{
    const QString title = tr("Fedora Remix DDE Installer");
    m_titleLabel->setText(title);
    setWindowTitle(title);
}
